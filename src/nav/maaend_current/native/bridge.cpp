// SPDX-License-Identifier: AGPL-3.0-only
// Modified 2026-12-28. Single-destination host adapter for MaaEnd b7c5f435.
// Uses the native route planner, tracker and controllers. All poses, times and
// input ownership belong to the caller. No Maa context, screen or OS input.
#include <algorithm>
#include <cmath>
#include <memory>
#include "MapNavigator/control/motion_controller.h"
#include "MapNavigator/navi_math.h"
#include "MapNavigator/navi_param.h"
#include "MapNavigator/planning/navmesh_cache.h"
#include "MapNavigator/planning/navmesh_path_expander.h"
#include "MapNavigator/planning/route_tracker.h"
#include "MapNavigator/process_state.h"
#include "MapNavigator/state_machine/steering_loop.h"

#include "MapNavigator/state_machine/internal.h"
#include "MapNavigator/state_machine/move_jump.h"
#include "MapNavigator/state_machine/steering.h"
#include "MapNavigator/state_machine/replan.h"

namespace mapnavigator {
#include "MapNavigator/state_machine/tracking.inc"
// The host releases movement, then requests a fresh expansion without jumps.
bool AbandonMoveJump(Navigator*, const char*) { return true; }
bool StopMoveJumps(Navigator*, const char*) { return true; }
}

using namespace mapnavigator;
#define API extern "C" __declspec(dllexport)

namespace {
struct Command {
    int forward, reset_ms, jump_ms, sprint_ms, yaw_count, yaw[3], index, replan;
    int wait_ms, dash_ms;
    double target, remaining, cross_track;
};
static_assert(kSteeringMaxBatchesPerTick == 3 && sizeof(Command) == 72);

struct Run {
    InputBackend backend;
    Motion motion = MakeMotion(&backend);
    NavProcessState process;
    NavigationRuntimeState runtime;
    NavRun corridor;
    Session session;
    NaviParam param;
    NaviPosition position;
    Navigator nav{&param, &backend, &session, &motion, &position, &process, runtime, corridor};
    size_t count = 0;
    int jumps = 0, detours = 0;
    TimePoint last_jump{};
    navmesh::WorldPoint recovery_start{};
    double stuck_heading = 0;

    int tick(const NaviPosition& pos, Command& cmd) {
        position = pos;
        auto& flow = runtime.flow;
        const auto now = pos.timestamp;
        NavigateTick t{};
        t.started_at = std::chrono::steady_clock::now();
        t.now = now;
        t.gap_ms = IsUnset(flow.last_tick_started_at) ? 0 : ElapsedMs(flow.last_tick_started_at, now);
        if (!flow.tick_seq++) flow.navigate_started_at = now;
        flow.last_tick_started_at = now;
        t.fix = read_fix(nav, now);
        backend.yaw.clear();
        backend.wait_ms = backend.dash_ms = backend.reset_ms = backend.jump_ms = backend.sprint_ms = 0;
        t.route = advance_and_measure_route(&nav);
        tick_nav_run(&nav, &t);
        consume_corridor_passed_waypoints(&nav, &t);
        if (!t.route.valid || !HasCurrentWaypoint(session)) return -1;
        auto& result = t.nav_run_result;
        t.waypoint = CurrentWaypoint(session);
        t.arrival_distance = t.route.arrival_band;
        // Keep the last node until the caller verifies the requested radius and deck.
        if (session.current_node_idx + 1 < session.current_path.size() && t.route.startup_motion_confirmed
            && t.route.waypoint_distance <= t.arrival_distance && !ShortOfDrop(t.waypoint, pos)) {
            LeaveCurrentWaypoint(&session, ActionType::RUN, "arrived");
            ResetOnWaypointAdvance(&runtime);
            t.route = advance_and_measure_route(&nav);
            if (!t.route.valid) return -1;
            t.waypoint = CurrentWaypoint(session);
            t.arrival_distance = t.route.arrival_band;
            tick_nav_run(&nav, &t);
        }
        cmd.index = static_cast<int>(session.current_node_idx);
        cmd.replan = static_cast<int>(result.replanned_with);
        cmd.target = MoveJumpAimHeading(nav).value_or(EffectiveRouteHeading(result, t.route));
        cmd.remaining = result.has_corridor_heading ? result.remaining_to_anchor : t.route.waypoint_distance;
        cmd.cross_track = result.cross_track;
        t.effective_progress = observe_navigation_progress(&nav, t.route, result.straight_to_anchor, t.nav_run_anchor_index, t.now);
        if (result.replanned_with == NavRunReplanReason::OffCorridor) ResetProgress(&session);
        t.stalled_ms = StalledMs(session, t.now);
        if (HardStalledMs(session, t.now) >= kDynamicRecoveryTotalTimeoutMs) return -1;
        if (jumps && std::hypot(pos.x - recovery_start.x, pos.y - recovery_start.y) >= kDynamicRecoveryResetDistance) jumps = 0;
        if (!MoveJumpHoldsCourse(nav) &&
            (flow.futile_forward_reasserts >= kForwardHoldFutileReassertsBeforeRecovery || t.stalled_ms >= kObstacleRecoveryMinTriggerMs)
            && (IsUnset(last_jump) || ElapsedMs(last_jump, now) >= kDynamicRecoveryRetryIntervalMs)) {
            if (jumps >= kRecoveryJumpAttemptsBeforeDetour) {
                stuck_heading = cmd.target;
                return 2; // pause the host before the expensive synchronous detour
            }
            if (!jumps++) recovery_start = {pos.x, pos.y};
            ApplyLocalAction(&motion, LocalDriverAction::JumpForward);
            last_jump = now;
            ResetStallCounters(&flow);
            ResetProgress(&session);
        } else {
            t.heading_error = SteerAlongCorridor(&nav, t);
            if (RunMoveJump(&nav, t) != TickStep::Next) return 1;
            if (MoveJumpDropsSprint(nav) && SprintCancellable(motion)) CancelSprint(&motion);
            motion.sprint_suppressed = MoveJumpSprintQuiet(nav);
            UpdateAutoSprint(&nav, t);
            if (backend.sprint_ms) motion.last_sprint_sent_at = now;
        }
        cmd.forward = backend.movement.forward;
        cmd.reset_ms = backend.reset_ms;
        cmd.jump_ms = backend.jump_ms;
        cmd.sprint_ms = backend.sprint_ms;
        cmd.wait_ms = backend.wait_ms;
        cmd.dash_ms = backend.dash_ms;
        cmd.yaw_count = static_cast<int>(backend.yaw.size());
        std::copy(backend.yaw.begin(), backend.yaw.end(), cmd.yaw);
        return 0;
    }
};
}

API int current_abi() { return 4; }

API int current_detour(Run* run) noexcept {
    try {
        if (++run->detours > kRecoveryDetourAttemptsBeforeUnstick) return 0;
        const auto anchor = ResolveWalkableAnchor(run->session, run->position);
        if (!anchor || !TryVirtualNoGoReplan(&run->nav, "stuck", anchor->first, anchor->second,
                                              run->position, run->stuck_heading)) return 0;
        run->jumps = 0;
        ResetStallCounters(&run->runtime.flow);
        ResetProgress(&run->session);
        return 1;
    } catch (...) { return 0; }
}

// A minimap identifies a layer but does not measure elevation. Verify the
// actual walkable decks under the fix; never use the requested height to
// pick between overlapping decks.
API int current_deck(const char* dir, const char* zone, double x, double y, double floor, double goal) noexcept {
    try {
        NaviParam param;
        param.navmesh_dir = dir;
        param.map_name = zone;
        const auto loaded = LoadZoneNavmesh(param, zone);
        if (!loaded.mesh) return -1;
        auto& m = *loaded.mesh;
        auto decks = navmesh::recast::RecastDecksNear(&m.engine, m.pack, m.planner, loaded.navmesh_zone,
                                                       {x, y}, kMeasurementDefaultPositionQuantum);
        constexpr double band = navmesh::recast::kDeckBand;
        if (decks.size() > 1 && std::isfinite(floor))
            std::erase_if(decks, [=](double h) {return std::abs(h - floor) > band;});
        if (decks.size() != 1) return -1;
        return std::abs(decks[0] - goal) <= band;
    } catch (...) { return -1; }
}

API int current_plan(Run** out, const char* dir, const char* zone, const char* start_tier, const char* goal_tier,
                     double sx, double sy, double start_y, double gx, double gy, double goal_y, int allow_jump) noexcept {
    try {
        auto run = std::make_unique<Run>();
        auto& param = run->param;
        param.map_name = zone;
        param.navmesh_dir = dir;
        param.heading_source = HeadingSource::Character;
        const auto loaded = LoadZoneNavmesh(param, zone);
        if (!loaded.mesh) return -1;
        const auto& pack = loaded.mesh->pack;
        auto layer = [&](const char* name) { return navmesh::FindBaseNavZoneByName(pack, name); };
        const auto* base = layer(zone);
        const auto* start = *start_tier ? layer(start_tier) : base;
        const auto* goal = *goal_tier ? layer(goal_tier) : base;
        if (!base || !start || !goal || navmesh::GeometryZoneId(pack, start->zone_id) != base->zone_id
            || navmesh::GeometryZoneId(pack, goal->zone_id) != base->zone_id) return -2;
        NaviPosition pos{};
        pos.x = sx; pos.y = sy; pos.zone_id = zone; pos.valid = true;
        if (std::isfinite(start_y)) pos.floor_y = start_y;
        if (start->floor_y > navmesh::kBaseNavFloorYValidMin) pos.zone_floor_y = start->floor_y;
        Waypoint dest{.x = gx, .y = gy, .action = ActionType::NAVMESH};
        if (std::isfinite(goal_y)) dest.target_deck_y = goal_y;
        if (navmesh::IsTierZone(*goal)) {
            const auto& t = goal->transform;
            if (!t[0] || !t[2]) return -2;
            dest.target_tier = goal->name;
            dest.x = (gx - t[1]) / t[0];
            dest.y = (gy - t[3]) / t[2];
        }
        param.boat_enabled = param.lifter_enabled = param.jump_pad_enabled = false;
        param.move_jump_enabled = allow_jump != 0;
        param.path = {dest};
        std::vector<Waypoint> expanded;
        if (!ExpandNavmeshWaypoints(&expanded, nullptr, nullptr, param, pos, {})) return -3;
        if (expanded.empty()) return -4;
        param.path = std::move(expanded);
        run->session = MakeSession(param.path, pos);
        run->count = param.path.size();
        run->motion.enable_local_driver = param.enable_local_driver;
        run->motion.enable_sprint = param.enable_sprint;
        sensitivity::BeginRun(&run->process.sensitivity, 0);
        *out = run.release();
        return static_cast<int>((*out)->count);
    } catch (...) { return -5; }
}

API void current_point(Run* run, int index, double* xy) noexcept {
    if (index < 0 || static_cast<size_t>(index) >= run->count) return;
    const auto& node = run->param.path[index];
    xy[0] = node.x; xy[1] = node.y;
}

API int current_tick(Run* run, double x, double y, double height, double angle, double camera, double elapsed, Command* command) noexcept {
    try {
        NaviPosition pos{};
        pos.x = x; pos.y = y; pos.angle = angle;
        if (std::isfinite(camera)) pos.camera_angle = camera;
        if (std::isfinite(height)) pos.floor_y = height;
        pos.zone_id = run->param.map_name;
        pos.valid = true;
        pos.timestamp = TimePoint(std::chrono::milliseconds(1 + std::llround(elapsed * 1000)));
        return run->tick(pos, *command);
    } catch (...) { return -1; }
}

API void current_free(Run* run) noexcept { delete run; }
