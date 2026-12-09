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
#include <algorithm>
#include <cstdint>
#include <stdexcept>
#include <vector>

#include <gtest/gtest.h>
#include <GridIndexOperatorHandler.hpp>

namespace NES
{
namespace
{
GridIndexOperatorHandler::Entry entry(uint64_t id, uint64_t version, double lon, double lat)
{
    return {
        .id = id,
        .version = version,
        .ts = 1000,
        .update_ts = 900,
        .batch = version,
        .state = 1,
        .lon = lon,
        .lat = lat,
        .delay_s = 120,
    };
}

void setRectangle(GridIndexOperatorHandler& handler, double minLon, double maxLon, double minLat, double maxLat)
{
    handler.updateRectangle({minLon, maxLon, minLat, maxLat});
}
}

TEST(GridIndexOperatorHandlerTest, StoresNewerEntryAndQueriesIt)
{
    GridIndexOperatorHandler handler;
    const auto incoming = entry(7, 10, 13.40, 52.51);

    EXPECT_TRUE(handler.apply(incoming.id, incoming));

    const auto matches = handler.rectangleQuery();
    ASSERT_EQ(matches.size(), 1);
    EXPECT_EQ(matches.front().id, incoming.id);
    EXPECT_EQ(matches.front().version, incoming.version);
    EXPECT_EQ(matches.front().lon, incoming.lon);
    EXPECT_EQ(matches.front().lat, incoming.lat);
    EXPECT_EQ(matches.front().delay_s, incoming.delay_s);
}

TEST(GridIndexOperatorHandlerTest, RejectsEqualAndOlderVersionsWithoutChangingStoredEntry)
{
    GridIndexOperatorHandler handler;
    ASSERT_TRUE(handler.apply(7, entry(7, 10, 13.40, 52.51)));
    setRectangle(handler, 13.40, 13.40, 52.51, 52.51);

    EXPECT_FALSE(handler.apply(7, entry(7, 10, 13.60, 52.65)));
    EXPECT_FALSE(handler.apply(7, entry(7, 9, 13.60, 52.65)));

    const auto matches = handler.rectangleQuery();
    ASSERT_EQ(matches.size(), 1);
    EXPECT_EQ(matches.front().version, 10);
    EXPECT_DOUBLE_EQ(matches.front().lon, 13.40);
    EXPECT_DOUBLE_EQ(matches.front().lat, 52.51);
}

TEST(GridIndexOperatorHandlerTest, NewerPositionMovesIdBetweenCells)
{
    GridIndexOperatorHandler handler;
    setRectangle(handler, 13.20, 13.60, 52.35, 52.65);
    ASSERT_TRUE(handler.apply(7, entry(7, 10, 13.20, 52.35)));

    ASSERT_TRUE(handler.apply(7, entry(7, 11, 13.60, 52.65)));

    setRectangle(handler, 13.20, 13.20, 52.35, 52.35);
    EXPECT_TRUE(handler.rectangleQuery().empty());

    setRectangle(handler, 13.60, 13.60, 52.65, 52.65);
    const auto matches = handler.rectangleQuery();
    ASSERT_EQ(matches.size(), 1);
    EXPECT_EQ(matches.front().version, 11);
}

TEST(GridIndexOperatorHandlerTest, StoresNewerEntryOutsideActiveRectangle)
{
    GridIndexOperatorHandler handler;
    setRectangle(handler, 13.39, 13.41, 52.50, 52.52);

    const auto outside = entry(7, 10, 13.60, 52.65);
    EXPECT_FALSE(handler.apply(outside.id, outside));
    EXPECT_TRUE(handler.rectangleQuery().empty());

    setRectangle(handler, 13.59, 13.61, 52.64, 52.66);
    const auto matches = handler.rectangleQuery();
    ASSERT_EQ(matches.size(), 1);
    EXPECT_EQ(matches.front().version, outside.version);
}

TEST(GridIndexOperatorHandlerTest, IncludesGridMaximumBoundary)
{
    GridIndexOperatorHandler handler;
    setRectangle(handler, 13.8, 13.8, 52.7, 52.7);
    const auto maxBoundaryEntry = entry(7, 1, 13.8, 52.7);

    EXPECT_TRUE(handler.apply(maxBoundaryEntry.id, maxBoundaryEntry));

    const auto matches = handler.rectangleQuery();
    ASSERT_EQ(matches.size(), 1);
    EXPECT_EQ(matches.front().id, maxBoundaryEntry.id);
}

TEST(GridIndexOperatorHandlerTest, RejectsInvalidRectangle)
{
    GridIndexOperatorHandler handler;
    EXPECT_THROW(setRectangle(handler, 13.5, 13.4, 52.5, 52.6), std::invalid_argument);
    EXPECT_THROW(setRectangle(handler, 13.4, 13.5, 52.6, 52.5), std::invalid_argument);
}

TEST(GridIndexOperatorHandlerTest, CapacityLimitDoesNotEvictExistingEntry)
{
    GridIndexOperatorHandler handler(1);
    ASSERT_TRUE(handler.apply(1, entry(1, 10, 13.40, 52.51)));

    EXPECT_THROW(handler.apply(2, entry(2, 1, 13.41, 52.52)), std::runtime_error);
    EXPECT_FALSE(handler.apply(1, entry(1, 9, 13.40, 52.51)));

    const auto matches = handler.rectangleQuery();
    ASSERT_EQ(matches.size(), 1);
    EXPECT_EQ(matches.front().id, 1);
    EXPECT_EQ(matches.front().version, 10);
}
}
