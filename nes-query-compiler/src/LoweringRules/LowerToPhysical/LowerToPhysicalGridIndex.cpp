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
    Code was mostly suggested by Copilot, and then modified by Steffen.
*/

#include <LoweringRules/LowerToPhysical/LowerToPhysicalGridIndex.hpp>

#include <memory>
#include <vector>

#include <Functions/FunctionProvider.hpp>
#include <LoweringRules/AbstractLoweringRule.hpp>
#include <Operators/GridIndexLogicalOperator.hpp>
#include <Operators/LogicalOperator.hpp>
#include <Traits/FieldMappingTrait.hpp>
#include <Traits/MemoryLayoutTypeTrait.hpp>
#include <Util/SchemaFactory.hpp>
#include <ErrorHandling.hpp>
#include <GridIndexOperatorHandler.hpp>
#include <GridIndexPhysicalOperator.hpp>
#include <LoweringRuleRegistry.hpp>
#include <PhysicalOperator.hpp>
#include <Functions/FieldAccessLogicalFunction.hpp>
#include <Functions/UnboundFieldAccessLogicalFunction.hpp>

namespace NES
{

LoweringRuleResultSubgraph LowerToPhysicalGridIndex::apply(LogicalOperator logicalOperator)
{
    const auto latest = logicalOperator.getAs<GridIndexLogicalOperator>();
    const auto function = latest->getKey();
    const auto func
        = QueryCompilation::FunctionProvider::lowerFunction(function, *latest->getChild()->getTraitSet().get<FieldMappingTrait>());
    const auto traitSet = logicalOperator.getTraitSet();

    const auto memoryLayoutTypeTrait = traitSet.get<MemoryLayoutTypeTrait>();
    const auto memoryLayoutType = memoryLayoutTypeTrait->memoryLayout;

    const auto outputSchema = createPhysicalOutputSchema(traitSet);
    const auto inputSchema = createPhysicalOutputSchema(latest->getChild()->getTraitSet());

    const auto handlerId = getNextOperatorHandlerId();
    auto handler = std::make_shared<GridIndexOperatorHandler>();
    const auto version = QueryCompilation::FunctionProvider::lowerFunction(
        latest->getVersion(), *latest->getChild()->getTraitSet().get<FieldMappingTrait>());


    /// Lower the input fields for ts, update_ts, batch, state, lon, lat, and delay_s
    const auto child = latest->getChild();
    const auto& fieldMapping = *child->getTraitSet().get<FieldMappingTrait>();

    auto lowerInputField = [&](std::string name) {
        LogicalFunction field = UnboundFieldAccessLogicalFunction{
            Identifier::parse(std::move(name))};
        const auto boundField = field.withInferredDataType(child->getOutputSchema());
        return QueryCompilation::FunctionProvider::lowerFunction(boundField, fieldMapping);
    };

    const auto ts = lowerInputField("ts");
    const auto updateTs = lowerInputField("update_ts");
    const auto batch = lowerInputField("batch");
    const auto state = lowerInputField("state");
    const auto lon = lowerInputField("lon");
    const auto lat = lowerInputField("lat");
    const auto delaySeconds = lowerInputField("delay_s");
    const auto minLon = lowerInputField("minLon");
    const auto maxLon = lowerInputField("maxLon");
    const auto minLat = lowerInputField("minLat");
    const auto maxLat = lowerInputField("maxLat");

    auto resolveOutputField = [&](std::string name) {
        LogicalFunction field = UnboundFieldAccessLogicalFunction{
            Identifier::parse(std::move(name))};
        const auto bound = field.withInferredDataType(child->getOutputSchema());
        const auto& boundField = bound.getAs<FieldAccessLogicalFunction>()->getField();

        const auto mapped = fieldMapping.getMapping(boundField.unbound());
        INVARIANT(mapped.has_value(), "No field mapping found for {}", boundField);
        return *mapped;
    };

    GridIndexPhysicalOperator::OutputFields outputFields{
        .id = resolveOutputField("id"),
        .ts = resolveOutputField("ts"),
        .updateTs = resolveOutputField("update_ts"),
        .batch = resolveOutputField("batch"),
        .state = resolveOutputField("state"),
        .lon = resolveOutputField("lon"),
        .lat = resolveOutputField("lat"),
        .delaySeconds = resolveOutputField("delay_s"),
    };

    auto physicalOperator = GridIndexPhysicalOperator(func, version, ts, updateTs, batch, state, lon, lat, delaySeconds, minLon, maxLon, minLat, maxLat, outputFields, handlerId);
    const auto wrapper = std::make_shared<PhysicalOperatorWrapper>(
        physicalOperator,
        inputSchema,
        outputSchema,
        memoryLayoutType,
        memoryLayoutType,
        handlerId,
        handler,
        PhysicalOperatorWrapper::PipelineLocation::INTERMEDIATE);

    /// Creates a physical leaf for each logical leaf. Required, as this operator can have any number of sources.
    std::vector leaves(logicalOperator.getChildren().size(), wrapper);
    return {.root = wrapper, .leaves = {leaves}};
};
}
