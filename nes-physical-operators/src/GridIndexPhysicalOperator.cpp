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

#include <cstdint>
#include <cstring>
#include <stdexcept>
#include <DataTypes/VarVal.hpp>
#include <Interface/Record.hpp>
#include <ExecutionContext.hpp>
#include <GridIndexOperatorHandler.hpp>
#include <GridIndexPhysicalOperator.hpp>
#include <function.hpp>

namespace NES
{
namespace
{
bool applyEntry(
    OperatorHandler* handler,
    uint64_t id,
    uint64_t version,
    uint64_t ts,
    uint64_t updateTs,
    uint64_t batch,
    uint64_t state,
    double lon,
    double lat,
    int64_t delaySeconds,
    bool delayIsNull)
{
    GridIndexOperatorHandler::Entry entry{
        .id = id,
        .version = version,
        .ts = ts,
        .update_ts = updateTs,
        .batch = batch,
        .state = state,
        .lon = lon,
        .lat = lat,
        .delay_s = delayIsNull ? std::nullopt : std::optional<int64_t>{delaySeconds},
    };

    return static_cast<GridIndexOperatorHandler*>(handler)->apply(id, entry);
}
bool updateRectangle(
        OperatorHandler* handler,
        double minLon,
        double maxLon,
        double minLat,
        double maxLat)
{
    static_cast<GridIndexOperatorHandler*>(handler)->updateRectangle(
        GridIndexOperatorHandler::RectangleBoundary{minLon, maxLon, minLat, maxLat});
    return true;
}

struct QueryResult
{
    uint64_t id;
    uint64_t ts;
    uint64_t updateTs;
    uint64_t batch;
    uint64_t state;
    double lon;
    double lat;
    int64_t delaySeconds;
    bool delayIsNull;
};

/// This function performs a rectangle query on the GridIndexOperatorHandler and writes the results into a provided buffer.
/// The Buffer was written with the help of Copilot, after compile errors were encountered with a nautilus invoke of rectangleQuery that returns a vector of structs.
uint64_t rectangleQueryInto(OperatorHandler* handler, int8_t* resultBuffer, uint64_t capacity)
{
    const auto matches = static_cast<GridIndexOperatorHandler*>(handler)->rectangleQuery();
    if (matches.size() > capacity)
    {
        throw std::runtime_error("GridIndex rectangle query exceeded its result buffer capacity");
    }

    for (std::size_t i = 0; i < matches.size(); ++i)
    {
        const auto& entry = matches[i];
        const QueryResult result{
            .id = entry.id,
            .ts = entry.ts,
            .updateTs = entry.update_ts,
            .batch = entry.batch,
            .state = entry.state,
            .lon = entry.lon,
            .lat = entry.lat,
            .delaySeconds = entry.delay_s.value_or(0),
            .delayIsNull = !entry.delay_s.has_value(),
        };
        std::memcpy(resultBuffer + i * sizeof(QueryResult), &result, sizeof(QueryResult));
    }
    return matches.size();
}

/// Creates a NES::Record from a QueryResult entry, using the provided output field mapping.
/// This function is used to convert the results of a rectangle query into NES::Record objects that can be processed by the downstream operators.
/// It was created with the help of Copilot.
NES::Record makeRecord(
    nautilus::val<QueryResult*> entry,
    const GridIndexPhysicalOperator::OutputFields& fields)
{
    NES::Record result;
    const nautilus::val<uint64_t> id = entry.get(&QueryResult::id);
    const nautilus::val<uint64_t> ts = entry.get(&QueryResult::ts);
    const nautilus::val<uint64_t> updateTs = entry.get(&QueryResult::updateTs);
    const nautilus::val<uint64_t> batch = entry.get(&QueryResult::batch);
    const nautilus::val<uint64_t> state = entry.get(&QueryResult::state);
    const nautilus::val<double> lon = entry.get(&QueryResult::lon);
    const nautilus::val<double> lat = entry.get(&QueryResult::lat);
    const nautilus::val<int64_t> delay = entry.get(&QueryResult::delaySeconds);
    const nautilus::val<bool> delayIsNull = entry.get(&QueryResult::delayIsNull);

    result.write(fields.id, VarVal{id});
    result.write(fields.ts, VarVal{ts});
    result.write(fields.updateTs, VarVal{updateTs});
    result.write(fields.batch, VarVal{batch});
    result.write(fields.state, VarVal{state});
    result.write(fields.lon, VarVal{lon});
    result.write(fields.lat, VarVal{lat});
    result.write(
        fields.delaySeconds,
        VarVal{delay, true, delayIsNull});

    return result;
}
}

void GridIndexPhysicalOperator::execute(ExecutionContext& ctx, Record& record) const
{
    auto& arena = ctx.pipelineMemoryProvider.arena;
    const auto handler = ctx.getGlobalOperatorHandler(handlerId);
    const auto idValue = idFunction.execute(record, arena).getRawValueAs<nautilus::val<uint64_t>>();
    const auto versionValue = versionFunction.execute(record, arena).getRawValueAs<nautilus::val<uint64_t>>();
    const auto tsValue = tsFunction.execute(record, arena).getRawValueAs<nautilus::val<uint64_t>>();
    const auto updateTsValue = updateTsFunction.execute(record, arena).getRawValueAs<nautilus::val<uint64_t>>();
    const auto batchValue = batchFunction.execute(record, arena).getRawValueAs<nautilus::val<uint64_t>>();
    const auto stateValue = stateFunction.execute(record, arena).getRawValueAs<nautilus::val<uint64_t>>();
    const auto lonValue = lonFunction.execute(record, arena).getRawValueAs<nautilus::val<double>>();
    const auto latValue = latFunction.execute(record, arena).getRawValueAs<nautilus::val<double>>();


    const auto delayValue = delaySecondsFunction.execute(record, arena);
    const auto delaySecondsValue = delayValue.getRawValueAs<nautilus::val<int64_t>>();

    /// If the id is 1, this is a rectangle update, so we update the rectangle in the handler and then query for all entries within the rectangle and emit them.
    if (idValue == 1)
    {
        const auto minLonValue = minlonFunction.execute(record, arena).getRawValueAs<nautilus::val<double>>();
        const auto maxLonValue = maxlonFunction.execute(record, arena).getRawValueAs<nautilus::val<double>>();
        const auto minLatValue = minlatFunction.execute(record, arena).getRawValueAs<nautilus::val<double>>();
        const auto maxLatValue = maxlatFunction.execute(record, arena).getRawValueAs<nautilus::val<double>>();

        nautilus::invoke(updateRectangle, handler, minLonValue, maxLonValue, minLatValue, maxLatValue);

        const auto resultBufferSize = sizeof(QueryResult) * GridIndexOperatorHandler::DefaultCapacity;
        const auto resultBuffer = ctx.allocateMemory(nautilus::val<size_t>{resultBufferSize});
        const auto matchCount = nautilus::invoke(
            rectangleQueryInto,
            handler,
            resultBuffer,
            nautilus::val<uint64_t>{GridIndexOperatorHandler::DefaultCapacity});

        const auto typedResultBuffer = static_cast<nautilus::val<QueryResult*>>(resultBuffer);
        for (nautilus::val<uint64_t> i{0}; i < matchCount; ++i)
        {
            const auto entry = typedResultBuffer + i;
            auto result = makeRecord(entry, outputFieldsFunction);
            executeChild(ctx, result);
        }
    }

    /// If the id is not 1, it follows the same logic as the LatestByKey operator.
    else
    {
        if (nautilus::invoke(
                applyEntry,
                handler,
                idValue,
                versionValue,
                tsValue,
                updateTsValue,
                batchValue,
                stateValue,
                lonValue,
                latValue,
                delaySecondsValue,
                delayValue.isNull()))
        {
            executeChild(ctx, record);
        }
    }
}
}
