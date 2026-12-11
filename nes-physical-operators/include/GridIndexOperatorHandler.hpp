/*
    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at

        https://www.apache.org/licenses/LICENSE-2.0

    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.
*/

/*
    Copied and modified from the LatestByKey operator.
    Code was planned and started by Steffen, and then completed by inline suggestions from Copilot.
    Compile errors were fixed with the help of Copilot.
*/

#pragma once

#include <cstddef>
#include <cstdint>
#include <mutex>
#include <stdexcept>
#include <unordered_map>
#include <optional>
#include <vector>
#include <cmath>
#include <algorithm>

#include <stddef.h>
#include <stdint.h>

#include <Runtime/Execution/OperatorHandler.hpp>

namespace NES
{
/// A grid index operator handler that maintains a grid of entries based on their longitude and latitude coordinates.
/// It supports applying entries, updating the active rectangle for filtering, and querying for entries within the active rectangle.
class GridIndexOperatorHandler final : public OperatorHandler
{
public:
    static constexpr std::size_t DefaultCapacity = 100000;

    struct RectangleBoundary {
        double minLon{13.375};
        double maxLon{13.43};
        double minLat{52.485};
        double maxLat{52.54};
    };

    struct Entry {
        uint64_t id;
        uint64_t version;   // update_ts * 2^32 + batch
        uint64_t ts;
        uint64_t update_ts;
        uint64_t batch;
        uint64_t state;
        double lon;
        double lat;
        std::optional<int64_t> delay_s;
    };

    explicit GridIndexOperatorHandler(size_t capacity = DefaultCapacity) : capacity(capacity), cells(rows * cols) { }


    void start(PipelineExecutionContext&) override { }

    void stop(QueryTerminationType, PipelineExecutionContext&) override { }



    /// Applies an entry to the grid index, returning true if the entry was accepted and false if it was rejected due to versioning or rectangle filtering.
    /// Also updates the cell membership if the entry has moved to a different cell.
    bool apply(uint64_t key, const Entry& entry)
    {
        const std::lock_guard lock(mutex);
        const auto found = entries.find(key);

        if (found != entries.end() && entry.version <= found->second.version)
        {
            return false;
        }
        if (found == entries.end() && entries.size() >= capacity)
        {
            throw std::runtime_error("GridIndex key capacity exceeded; restart or partition the query");
        }

        const auto newCellIndex = cellIndexFor(entry.lon, entry.lat);

        const auto oldCell = cellMap.find(key);

        const auto oldCellIndex = oldCell == cellMap.end()
            ? std::optional<std::size_t>{}
            : std::optional<std::size_t>{oldCell->second};

        /// Update the cell membership if the entry has moved to a different cell
        if (oldCellIndex != newCellIndex)
        {
            if (oldCellIndex)
            {
                auto& oldCellIds = cells[*oldCellIndex];
                const auto idPosition = std::find(oldCellIds.begin(), oldCellIds.end(), key);
                if (idPosition == oldCellIds.end())
                {
                    throw std::logic_error("GridIndex cell membership is inconsistent");
                }
                oldCellIds.erase(idPosition);
            }
            if (newCellIndex)
            {
                cells[*newCellIndex].push_back(key);
                cellMap.insert_or_assign(key, *newCellIndex);
            }
            else
            {
                cellMap.erase(key);
            }
        }



        if (found != entries.end())
        {
            found->second = entry;
        }
        else
        {
            entries.emplace(key, entry);
        }
        const bool insideActiveRectangle =
            ((entry.lon >= activeRectangle.minLon && entry.lon <= activeRectangle.maxLon &&
            entry.lat >= activeRectangle.minLat && entry.lat <= activeRectangle.maxLat) || entry.id == 0); // id 0 is for batch border entries.

        return insideActiveRectangle;
    }

    /// Updates the active rectangle boundaries for filtering entries
    void updateRectangle(const RectangleBoundary& rectangle)
    {
        if (rectangle.minLon > rectangle.maxLon || rectangle.minLat > rectangle.maxLat)
        {
            throw std::invalid_argument("Rectangle minimum bounds must not exceed maximum bounds");
        }

        const std::lock_guard lock(mutex);
        activeRectangle = rectangle;
    }

    /// Returns a vector of entries that are within the active rectangle boundaries
    std::vector<Entry> rectangleQuery()
    {
        const std::lock_guard lock(mutex);
        std::vector<Entry> matches;

        const auto minLon = std::max(activeRectangle.minLon, gridExtent.minLon);
        const auto maxLon = std::min(activeRectangle.maxLon, gridExtent.maxLon);
        const auto minLat = std::max(activeRectangle.minLat, gridExtent.minLat);
        const auto maxLat = std::min(activeRectangle.maxLat, gridExtent.maxLat);

        if (minLon > maxLon || minLat > maxLat)
        {
            return matches;
        }

        const auto firstCell = cellIndexFor(minLon, minLat);
        const auto lastCell = cellIndexFor(maxLon, maxLat);
        if (!firstCell || !lastCell)
        {
            return matches;
        }

        const auto firstRow = *firstCell / cols;
        const auto firstCol = *firstCell % cols;
        const auto lastRow = *lastCell / cols;
        const auto lastCol = *lastCell % cols;

        for (auto row = firstRow; row <= lastRow; ++row)
        {
            for (auto col = firstCol; col <= lastCol; ++col)
            {
                for (const auto id : cells[row * cols + col])
                {
                    const auto entry = entries.find(id);
                    if (entry != entries.end()
                        && entry->second.lon >= activeRectangle.minLon
                        && entry->second.lon <= activeRectangle.maxLon
                        && entry->second.lat >= activeRectangle.minLat
                        && entry->second.lat <= activeRectangle.maxLat)
                    {
                        matches.push_back(entry->second);
                    }
                }
            }
        }

        return matches;
    }





private:
    /// Returns the cell index for the given longitude and latitude, or std::nullopt if the coordinates are out of bounds.
    [[nodiscard]] std::optional<std::size_t> cellIndexFor(double lon, double lat) const
    {
        if (!std::isfinite(lon) || !std::isfinite(lat)
            || lon < gridExtent.minLon || lon > gridExtent.maxLon
            || lat < gridExtent.minLat || lat > gridExtent.maxLat)
        {
            return std::nullopt;
        }

        const auto col = static_cast<std::size_t>(
            std::floor((lon - gridExtent.minLon) / (gridExtent.maxLon - gridExtent.minLon) * cols));
        const auto row = static_cast<std::size_t>(
            std::floor((lat - gridExtent.minLat) / (gridExtent.maxLat - gridExtent.minLat) * rows));

        // The maximum extent boundary belongs to the final row/column.
        return std::min(row, rows - 1) * cols + std::min(col, cols - 1);
    }

    const size_t capacity;
    const std::size_t rows{40};
    const std::size_t cols{80};
    const RectangleBoundary gridExtent{13.0, 13.8, 52.3, 52.7}; // grid extent
    std::mutex mutex;
    std::unordered_map<uint64_t, Entry> entries; // key should be the id of the Entry struct
    std::unordered_map<uint64_t, std::size_t> cellMap; // id -> flattened cell index
    std::vector<std::vector<uint64_t>> cells; // rows * cols
    RectangleBoundary activeRectangle; // Active rectangle boundaries for filtering entries

};
}
