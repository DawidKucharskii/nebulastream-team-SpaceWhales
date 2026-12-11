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
#include <optional>
#include <utility>
#include <Functions/PhysicalFunction.hpp>
#include <Runtime/Execution/OperatorHandler.hpp>
#include <PhysicalOperator.hpp>
#include <Interface/Record.hpp>

namespace NES
{
class GridIndexPhysicalOperator final : public PhysicalOperatorConcept
{
public:
    struct OutputFields
    {
        Record::RecordFieldIdentifier id;
        Record::RecordFieldIdentifier ts;
        Record::RecordFieldIdentifier updateTs;
        Record::RecordFieldIdentifier batch;
        Record::RecordFieldIdentifier state;
        Record::RecordFieldIdentifier lon;
        Record::RecordFieldIdentifier lat;
        Record::RecordFieldIdentifier delaySeconds;
    };
    GridIndexPhysicalOperator(
        PhysicalFunction id,
        PhysicalFunction version,
        PhysicalFunction ts,
        PhysicalFunction updateTs,
        PhysicalFunction batch,
        PhysicalFunction state,
        PhysicalFunction lon,
        PhysicalFunction lat,
        PhysicalFunction delaySeconds,
        PhysicalFunction minLon,
        PhysicalFunction maxLon,
        PhysicalFunction minLat,
        PhysicalFunction maxLat,
        OutputFields outputFields,
        OperatorHandlerId handlerId)
        : idFunction(std::move(id)),
          versionFunction(std::move(version)),
          tsFunction(std::move(ts)),
          updateTsFunction(std::move(updateTs)),
          batchFunction(std::move(batch)),
          stateFunction(std::move(state)),
          lonFunction(std::move(lon)),
          latFunction(std::move(lat)),
          delaySecondsFunction(std::move(delaySeconds)),
          minlonFunction(std::move(minLon)),
          maxlonFunction(std::move(maxLon)),
          minlatFunction(std::move(minLat)),
          maxlatFunction(std::move(maxLat)),
          outputFieldsFunction(std::move(outputFields)),
          handlerId(handlerId)
    {
    }

    void execute(ExecutionContext& ctx, Record& record) const override;

    [[nodiscard]] std::optional<PhysicalOperator> getChild() const override { return child; }

    void setChild(PhysicalOperator next) override { child = std::move(next); }

private:
    PhysicalFunction idFunction;
    PhysicalFunction versionFunction;
    PhysicalFunction tsFunction;
    PhysicalFunction updateTsFunction;
    PhysicalFunction batchFunction;
    PhysicalFunction stateFunction;
    PhysicalFunction lonFunction;
    PhysicalFunction latFunction;
    PhysicalFunction delaySecondsFunction;
    PhysicalFunction minlonFunction;
    PhysicalFunction maxlonFunction;
    PhysicalFunction minlatFunction;
    PhysicalFunction maxlatFunction;
    OutputFields outputFieldsFunction;
    OperatorHandlerId handlerId;
    std::optional<PhysicalOperator> child;
};
}
