"""Build MapLocator from the pinned MaaEnd source in an x64 MSVC developer shell.

Arguments: MapLocator source directory, include root (opencv2, onnxruntime,
meojson), MaaFramework runtime directory, destination DLL. No game or window API.
"""

import argparse
import re
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
UNITS = (
    "CameraOrientationPredictor",
    "CameraOrientationPreprocess",
    "MapAlgorithm",
    "MapLocator",
    "MatchStrategy",
    "MotionTracker",
    "YoloPredictor",
)
# MaaUtils adapters keep UTF-8 paths on Windows, including UNC and non-ASCII map names.
ADAPTERS = {
    "opencv2/opencv_modules.hpp": "#define HAVE_OPENCV_CORE\n#define HAVE_OPENCV_IMGPROC\n#define HAVE_OPENCV_IMGCODECS\n",
    "MaaUtils/NoWarningCV.hpp": """#include <opencv2/core.hpp>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>
""",
    "MaaUtils/Platform.h": r"""#include <filesystem>
#include <string>
#define MAA_NS okef
namespace okef {
inline std::filesystem::path path(const std::string& s) { return std::filesystem::u8path(s); }
inline std::string path_to_utf8_string(const std::filesystem::path& p) {
    const auto s = p.u8string(); return {s.begin(),s.end()};
}
inline std::wstring to_osstring(const std::string& s) { return path(s).wstring(); }
}
""",
    "MaaUtils/ImageIo.h": """#include "NoWarningCV.hpp"
#include "Platform.h"
#include <fstream>
namespace okef {
inline cv::Mat imread(const std::filesystem::path& p, int flags) {
    std::ifstream input(p, std::ios::binary);
    std::vector<unsigned char> b{std::istreambuf_iterator<char>(input),{}};
    return b.empty() ? cv::Mat() : cv::imdecode(b, flags);
}
}
""",
    "MaaUtils/Logger.h": """struct NullLog { template<typename T> NullLog& operator<<(const T&) { return *this; } };
#define LogTrace if (false) NullLog()
#define LogDebug LogTrace
#define LogInfo LogTrace
#define LogWarn LogTrace
#define LogError LogTrace
#define VAR(...) (__VA_ARGS__)
""",
    "boost/regex.hpp": """#include <regex>
namespace boost { using std::regex; using std::regex_search; using std::smatch; }
""",
}


def build(source, include, runtime, output):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        for name, content in ADAPTERS.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#pragma once\n" + content, encoding="utf-8")
        libs = []
        for name in ("opencv_world4_maa", "onnxruntime_maa"):
            dll = runtime / (name + ".dll")
            exports = subprocess.check_output(["dumpbin", "/exports", str(dll)], text=True, errors="replace")
            symbols = re.findall(r"^\s*\d+\s+[0-9A-F]+\s+[0-9A-F]+\s+(\S+)", exports, re.M)
            if not symbols:
                raise ValueError(f"No exports from {dll}")
            (root / "exports.def").write_text(f"LIBRARY {dll.name}\nEXPORTS\n" + "\n".join(symbols), encoding="ascii")
            libs.append(name + ".lib")
            subprocess.run(
                ["lib", "/nologo", "/def:exports.def", "/machine:x64", "/out:" + libs[-1]], cwd=root, check=True
            )
        output.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "cl",
                "/nologo",
                "/std:c++20",
                "/utf-8",
                "/bigobj",
                "/EHsc",
                "/O2",
                "/MD",
                "/LD",
                "/MP4",
                "/DNOMINMAX",
                "/DNDEBUG",
                "/I.",
                f"/I{include}",
                f"/I{source}",
                str(HERE / "bridge.cpp"),
                *(str(source / (unit + ".cpp")) for unit in UNITS),
                "/link",
                *libs,
                "/IMPLIB:locator.lib",
                f"/OUT:{output}",
            ],
            cwd=root,
            check=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "include", "runtime", "output"):
        parser.add_argument(key, type=lambda value: Path(value).resolve())
    build(**vars(parser.parse_args()))
