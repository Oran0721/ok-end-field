"""Rebuild the 64-bit Windows bridge in an x64 Native Tools command prompt.

By default reads source.zip. Pass --upstream to use three pinned codeload archives.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
ARCHIVES = {
    'src': ('MaaEnd/MaaEnd', 'b7c5f435daafe461907c8994e165cf280ee2b1e2',
            '47645348f0d3aefd60ed05387581a5b59b0c332adc7bdd18984519e7fb0fb827'),
    'zlib': ('madler/zlib', 'v1.3.2', '31fd9fee98812abcf147d0e103bc4d2f983c35a8d7a807a328a299f3a74e0050'),
    'meojson': ('MistEO/meojson', '91f6a7fd096c358497dd41a9875353422999e467',
                'ad7bb0dbd21c76b1632c4323a0df2a96d88c1bd658906af2be248911c839be8d'),
}
NAV = '''navi_domain_types navi_math planning/navigation_session planning/route_tracker
planning/nav_run_controller planning/navmesh_cache planning/navmesh_path_expander
state_machine/navigation_runtime_state state_machine/steering_loop state_machine/steering
state_machine/move_jump state_machine/anchors state_machine/replan
control/steering_controller control/motion_controller control/view_turn control/walk_mode
sensing/latency_detector sensing/latency_observer sensing/sensitivity_detector sensing/sensitivity_observer'''.split()
ZLIB = 'adler32 crc32 gzclose gzlib gzread gzwrite inflate inffast inftrees zutil deflate trees'.split()


SOURCE_SHA256 = '0ceb3d3765a4f9e923606e8179cad1cd0c9db753f9208e626f9411eb7f761c7e'


def source_files(work):
    for key, (repo, tag, digest) in ARCHIVES.items():
        path = work / f'{key}.zip'
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f'{path} requires https://codeload.github.com/{repo}/zip/{tag} SHA256 {digest}')
        with zipfile.ZipFile(path) as source:
            for item in source.namelist():
                rel = item.partition('/')[2]
                if key == 'src' and rel.startswith('agent/cpp-algo/source/'):
                    name = rel.removeprefix('agent/cpp-algo/source/')
                    include = (name.startswith('Navmesh/') and name.endswith(('.h', '.cpp'))
                               or name.startswith('MapLocator/') and name.endswith(('.h', '.cpp')) and 'MapLocateAction.' not in name
                               or name in {'Common/JsoncFile.h', 'Zipline/ZiplineFrames.h', 'Zipline/ZiplineStore.h'}
                               or name.startswith('MapNavigator/') and (name.endswith('.h') or
                                   name.removeprefix('MapNavigator/').removesuffix('.cpp') in NAV + ['state_machine/tracking']
                                   and name.endswith('.cpp')))
                    if not include:
                        continue
                elif key == 'meojson' and rel.startswith('include/') and not rel.endswith('/'):
                    name = 'meojson/' + rel.removeprefix('include/')
                elif key == 'zlib' and '/' not in rel and rel.endswith(('.h', '.c')):
                    name = 'zlib/' + rel
                else:
                    continue
                yield name, source.read(item)


def make_source_archive(work):
    # Fixed timestamps, paths, ordering and platform metadata for the bundled source.
    with zipfile.ZipFile(work / 'source.zip', 'w') as archive:
        for name, data in sorted(source_files(work)):
            info = zipfile.ZipInfo(name)
            info.create_system = 0
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    print(hashlib.sha256((work / 'source.zip').read_bytes()).hexdigest())


def unpack_local(build: Path):
    source = HERE / 'source.zip'
    if hashlib.sha256(source.read_bytes()).hexdigest() != SOURCE_SHA256:
        raise ValueError('MaaEnd source.zip checksum mismatch')
    with zipfile.ZipFile(source) as archive:
        archive.extractall(build)


def adapt(build):
    def header(path, text):
        target = build / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('#pragma once\n' + text + '\n', encoding='utf8')

    # Omit MaaFramework's UI notices, prompt scanning and log sinks.
    header('MaaFramework/MaaDef.h', 'struct MaaContext; struct MaaTasker;')
    header('MaaFramework/MaaAPI.h', '#include "MaaDef.h"')
    header('MaaUtils/Logger.h', '''namespace MAA_LOG_NS {
    enum class separator { none, space };
    struct Null { template<class T> Null operator<<(const T&) const { return {}; } };
}
#define LogDebug MAA_LOG_NS::Null{}
#define LogInfo LogDebug
#define LogWarn LogDebug
#define LogError LogDebug
#define VAR(...) 0''')
    header('MaaUtils/Platform.h', '''#include <filesystem>
namespace MAA_NS {
inline std::filesystem::path path(const std::string& s) { return std::filesystem::u8path(s); }
inline std::string path_to_utf8_string(const std::filesystem::path& p) {
    auto s = p.u8string(); return std::string(s.begin(), s.end());
}
}''')
    header('Common/notice.h', '''#include <initializer_list>
namespace common::notice {
inline int Text(const char*, std::initializer_list<long long>) { return 0; }
inline void Publish(MaaContext*, int) {}
}''')
    header('Common/paths.h', '''namespace common {
inline std::filesystem::path InstallPath(const std::filesystem::path& p) { return p; }
}''')
    header('utils.h', '')
    header('MapNavigator/sensing/prompt_scan_profile.h', 'namespace mapnavigator { struct PromptScanProfile {}; }')
    shutil.copyfile(HERE / 'backend.h', build / 'MapNavigator/Backend/backend.h')
    # Avoid a process-global worker thread whose destructor joins under the DLL loader lock.
    # Preserve upstream zone aliases, path selection and pack loader. Keep one mesh per thread.
    cache = build / 'MapNavigator/planning/navmesh_cache.cpp'
    src = cache.read_text(encoding='utf8')
    src = src[:src.index('using NavmeshTask =')] + src[src.index('std::filesystem::path resolve_navmesh_dir'):]
    src = src[:src.index('void PreloadNavmesh(')] + '''
std::shared_ptr<CachedNavmesh> LoadCachedNavmesh(const std::filesystem::path& path, const std::string& zone) {
    static thread_local std::string key;
    static thread_local std::shared_ptr<CachedNavmesh> mesh;
    auto next = build_navmesh_cache_key(path, zone);
    if (!mesh || key != next) {
        mesh = load_navmesh_pack(path, zone);
        key = next;
    }
    return mesh;
}
''' + src[src.index('ZoneNavmesh LoadZoneNavmesh('):]
    cache.write_text(src, encoding='utf8')
    # No account zipline store or asynchronous preload in the host.
    expander = build / 'MapNavigator/planning/navmesh_path_expander.cpp'
    src = expander.read_text(encoding='utf8')
    src = (src[:src.index('std::optional<ZiplineMountSpot>\n    pick_exit_aim_point')]
           + src[src.index('std::optional<double> try_append_zipline_leg('):src.index('    auto route = PlanZiplineRoute(')]
           + '    return std::nullopt;\n}\n' + src[src.index('struct NavmeshLegPlan'):])
    src = src[:src.index('void PreloadNavmeshWaypoints(')] + src[src.index('bool ExpandNavmeshWaypoints('):]
    expander.write_text(src, encoding='utf8')
    state = build / 'MapNavigator/state_machine/navigation_runtime_state.cpp'
    src = state.read_text(encoding='utf8').replace('    ResetZiplineNavigation(&runtime->zipline_ride);', '')
    state.write_text(src[:src.index('bool IsZiplineMounted(')] + '} // namespace mapnavigator\n', encoding='utf8')
    # These line ranges refer to the SHA-256 checked archive above. Retain complete
    # functions and leave out Maa prompts, zipline recovery and phase transitions.
    sm = build / 'MapNavigator/state_machine'

    def extract(name, *spans):
        lines = (sm / name).read_text(encoding='utf8').splitlines(keepends=True)
        return ''.join(''.join(lines[start-1:end]) for start, end in spans)

    header('MapNavigator/state_machine/navigation_state_machine.h', '''
#include "../navi_param.h"
#include "../control/motion_controller.h"
#include "../planning/navigation_session.h"
#include "../process_state.h"
#include "navigation_runtime_state.h"
namespace mapnavigator {
struct Navigator {
    NaviParam* param;
    InputBackend* input_backend;
    Session* session;
    Motion* motion_controller;
    NaviPosition* position;
    NavProcessState* process;
    NavigationRuntimeState& runtime_state;
    NavRun& nav_run;
    MaaContext* maa_context = nullptr;
};
}''')
    anchors = extract('anchors.cpp', (1, 99))
    (sm / 'anchors.cpp').write_text(anchors + '}\n', encoding='utf8')
    replan = extract('replan.cpp', (1, 18), (24, 24), (27, 132), (343, 426))
    (sm / 'replan.cpp').write_text(replan + '}\n', encoding='utf8')
    tracking = extract('tracking.cpp', (35, 159), (259, 262))
    tracking = tracking.replace('nav.position_provider->last_capture_was_black_screen || ', '')
    (sm / 'tracking.inc').write_text(tracking, encoding='utf8')
    steering = extract('steering.cpp', (1, 173))
    steering = steering.replace('std::chrono::steady_clock::now() : TimePoint{}', 'tick.now : TimePoint{}')
    (sm / 'steering.cpp').write_text(steering + '}\n', encoding='utf8')
    jump = sm / 'move_jump.cpp'
    src = jump.read_text(encoding='utf8').replace('SleepFor(static_cast<int>', 'nav->input_backend->wait_ms = (static_cast<int>')
    src = src.replace('SleepFor(navmesh::recast::kSprintJumpDelayMs);',
                      'nav->input_backend->dash_ms = navmesh::recast::kSprintJumpDelayMs;')
    src = src.replace('jump, std::chrono::steady_clock::now()',
                      'jump, tick.now + std::chrono::milliseconds(nav->input_backend->wait_ms + nav->input_backend->dash_ms)')
    jump.write_text(src, encoding='utf8')
    # The host supplies the clock. Replays and live ticks use the same time domain.
    loop = build / 'MapNavigator/state_machine/steering_loop.cpp'
    src = loop.read_text(encoding='utf8').replace('const auto steer_sent_at = std::chrono::steady_clock::now();',
                                                  'const auto steer_sent_at = now;')
    loop.write_text(src, encoding='utf8')


def compile_dll(work, bridge_only, upstream):
    build = work / 'build'
    flags = ['cl', '/nologo', '/O2', '/MT', '/utf-8', '/Gy', '/c', '/I.', '/Izlib', '/MP4']
    cpp = flags + ['/EHsc', '/std:c++20', '/bigobj', '/D_CRT_SECURE_NO_WARNINGS', '/DNOMINMAX']
    if not bridge_only:
        if upstream:
            for name, data in source_files(work):
                dst = build / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
        else:
            unpack_local(build)
        adapt(build)
        subprocess.run(flags + [f'zlib/{file}.c' for file in ZLIB], cwd=build, check=True)
    native = sorted(file.relative_to(build) for file in (build / 'Navmesh').glob('*.cpp'))
    native.extend(Path(f'MapNavigator/{name}.cpp') for name in NAV)
    if not bridge_only:
        subprocess.run(cpp + native, cwd=build, check=True)
    shutil.copyfile(HERE / 'bridge.cpp', build / 'bridge.cpp')
    subprocess.run(cpp + ['bridge.cpp'], cwd=build, check=True)
    objects = [f'{stem}.obj' for stem in ZLIB + [file.stem for file in native] + ['bridge']]
    subprocess.run(['link', '/nologo', '/dll', '/opt:ref', '/opt:icf', '/Brepro', '/out:maaend_current.dll', *objects],
                   cwd=build, check=True)
    out = ROOT / 'assets/maaend_current'
    out.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(build / 'maaend_current.dll', out / 'maaend_current.dll')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, default=Path(os.environ['TEMP']) / 'okef-nav-current')
    parser.add_argument('--bridge-only', action='store_true')
    parser.add_argument('--upstream', action='store_true')
    parser.add_argument('--pack', action='store_true', help='write a clean source.zip in --work from the pinned archives')
    args = parser.parse_args()
    if args.pack:
        make_source_archive(args.work.resolve())
    else:
        compile_dll(args.work.resolve(), args.bridge_only, args.upstream)
