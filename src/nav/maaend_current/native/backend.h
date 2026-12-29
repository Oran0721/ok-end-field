// SPDX-License-Identifier: AGPL-3.0-only
// Headless replacement for MapNavigator/Backend/backend.h. No OS input calls.
#pragma once
#include "backend_types.h"
#include "../sensing/sensitivity_observer.h"
#include <algorithm>
#include <vector>

namespace mapnavigator {
struct InputBackend {
    MovementState movement{};
    std::vector<int> yaw;
    int reset_ms = 0, jump_ms = 0, sprint_ms = 0;
    int wait_ms = 0, dash_ms = 0;
};
inline SteeringTransportProfile SteeringProfileOf(const InputBackend&) {
    // Backend/Desktop/desktop_input_backend.cpp DesktopSteeringProfile()
    return {.supports_concurrent_move_and_look = true, .min_send_interval_ms = 0,
            .min_emit_delta_deg = 1., .max_batch_delta_deg = 30., .action_quiet_period_ms = 0};
}
inline void SetMovementStateSync(InputBackend* b, MovementState state, int) { b->movement = state; }
inline void ResetForwardWalkSync(InputBackend* b, int ms) { b->reset_ms = ms; }
inline bool SupportsSprint(const InputBackend&) { return true; }
inline void TriggerSprintSync(InputBackend* b) { b->sprint_ms = kActionSprintPressMs; }
inline void TriggerJumpSync(InputBackend* b, int ms) { b->jump_ms = ms; }
inline bool SupportsWalkToggle(const InputBackend&) { return false; }
inline void ToggleWalkModeSync(InputBackend*) {}
inline bool SendViewDeltaSync(InputBackend* b, int dx, int) { b->yaw.push_back(dx); return true; }
inline void AdvanceHeadingEpoch(InputBackend*) {}
inline double TurnUnitsPerDegree(const InputBackend&, const sensitivity::SensitivityRun& run) {
    return std::clamp(ComputeDefaultUnitsPerDegree() * sensitivity::TurnUnitsScale(run),
                      kWin32TurnScaleMinUnitsPerDegree, kWin32TurnScaleMaxUnitsPerDegree);
}
}
