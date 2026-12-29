// SPDX-License-Identifier: AGPL-3.0-only
// Frame-only adapter to MaaEnd b7c5f435, MapLocator and sensing/position_provider.cpp.
#include <memory>
#include <cmath>
#include <cstring>
#include "MapLocator.h"

using namespace maplocator;
struct Reading {
    double x, y, score, camera, arrow, confidence;
    char zone[96];
};

extern "C" __declspec(dllexport) int locator_abi() noexcept { return 2; }

extern "C" __declspec(dllexport) MapLocator* locator_create(const char* images, const char* model, const char* camera) noexcept {
    try {
        auto locator = std::make_unique<MapLocator>();
        if (!InitializeLocator(locator.get(), {images, model, camera})) return nullptr;
        return locator.release();
    } catch (...) { return nullptr; }
}

extern "C" __declspec(dllexport) void locator_free(MapLocator* locator) noexcept { delete locator; }

extern "C" __declspec(dllexport) int locator_read(MapLocator* locator, unsigned char* bgr, int w, int h, Reading* out,
                                                   bool precise, bool global) noexcept {
    try {
        if (!locator || !out || !bgr || w <= 0 || h <= 0) return -1;
        cv::Mat frame(h, w, CV_8UC3, bgr), minimap;
        if (!TryExtractMinimap(frame, false, &minimap)) return -2;
        LocateOptions options;
        options.force_global_search = global;
        options.precise_position = precise;
        // Desktop defaults to character heading. Strict goal capture selects the camera.
        options.reject_occluded_frames = !precise;
        auto result = Locate(locator, minimap, options);
        if (result.status != LocateStatus::Success || !result.position) return 1 + static_cast<int>(result.status);
        const auto& p = *result.position;
        if (!std::isfinite(p.x) || !std::isfinite(p.y) || !std::isfinite(p.score) || (precise && p.score < options.loc_threshold)) return 7;
        out->x = p.x; out->y = p.y; out->score = p.score;
        out->arrow = result.rot.value_or(-1.0);
        out->camera = result.cam_rot ? result.cam_rot->rot : -1.0;
        out->confidence = result.cam_rot ? result.cam_rot->confidence : 0.0;
        if (p.zone_id.size() >= sizeof(out->zone)) return -3;
        std::memcpy(out->zone, p.zone_id.c_str(), p.zone_id.size() + 1);
        return 0;
    } catch (...) { return -4; }
}
