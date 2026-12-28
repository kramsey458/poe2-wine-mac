#!/usr/bin/env python3
"""Check the residency sets of patch 63 against a strict stand-in for Metal. No GPU, Wine or game.

The device functions are taken from the patched source, not copied into the test."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

BUILDS = {"plain": (), "address": ("-fsanitize=address,undefined", "-fno-sanitize-recover=all"), "thread": ("-fsanitize=thread",)}
STUBS = {
    "thread.hpp": "#pragma once\n#include <atomic>\n#include <condition_variable>\n#include <mutex>\n#include <thread>\n"
                  "namespace dxmt {\nusing mutex = std::mutex;\nusing condition_variable = std::condition_variable;\nnamespace this_thread {\n"
                  "inline uint32_t get_id() {\n  static std::atomic<uint32_t> last{0};\n  thread_local const uint32_t id = ++last;\n  return id;\n}\n}\n}\n",
    "util_string.hpp": "#pragma once\n#include <sstream>\nnamespace dxmt::str {\ntemplate <typename... A> std::string format(const A &...a) {\n"
                       "  std::stringstream s;\n  (s << ... << a);\n  return s.str();\n}\n}\n",
    "log/log.hpp": '#pragma once\n#include <cstdio>\n#include <string>\nnamespace dxmt {\nstruct Logger {\n'
                   '  static void info(const std::string &s) { std::printf("%s\\n", s.c_str()); }\n};\n}\n',
}


def section(text, first, stop):
    if text.count(first) != 1:
        raise SystemExit("FAIL expected one " + first)
    start = text.index(first)
    return text[start:text.index(stop, start)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Patched renderer src directory")
    parser.add_argument("--rounds", type=int, default=400)
    parser.add_argument("--sanitize", choices=sorted(BUILDS), action="append")
    parser.add_argument("--arch", choices=("arm64", "x86_64"), default=os.uname().machine)
    args = parser.parse_args()
    src = args.source.resolve(strict=True)
    device = (src / "d3d12/d3d12_device.cpp").read_text()
    queue = (src / "d3d12/d3d12_command_queue.cpp").read_text()
    # Attach the sets before the queue can be submitted to, and nowhere else.
    if queue.count("AttachResidency(") != 1 or "addResidencySet" in queue:
        raise SystemExit("FAIL a queue must get its sets from the device")
    section(queue, "device_->AttachResidency(queue_);", "return S_OK;")
    with tempfile.TemporaryDirectory(prefix="residency-check-") as tmp:
        root = Path(tmp)
        for name, text in STUBS.items():
            (root / name).parent.mkdir(exist_ok=True)
            (root / name).write_text(text)
        (root / "setup.inc").write_text(section(device, '    if (env::getEnvVar("DXMT_LAB_RESIDENCY")', "    format_inspector_.Inspect("))
        (root / "device.inc").write_text(section(device, "  void\n  AttachResidency(", "  InternalCommandLibrary &\n  GetLib()"))
        shutil.copyfile(src / "d3d12/residency_sets.hpp", root / "residency_sets.hpp")

        def run(name):
            exe = root / name
            subprocess.run(["/usr/bin/clang++", "-arch", args.arch, "-std=c++20", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                            "-Wno-unused-parameter", "-Wno-unused-private-field", *BUILDS[name], "-I", root, "-isystem", src / "winemetal",
                            Path(__file__).with_name("check63.cpp"), "-o", exe], check=True, timeout=120)
            return subprocess.run([exe, str(args.rounds)], capture_output=True, text=True, timeout=110,
                                  env=dict(PATH="/usr/bin:/bin", MallocNanoZone="0", TSAN_OPTIONS="exitcode=66 halt_on_error=1"))

        names = args.sanitize or list(BUILDS)
        failed = False
        with ThreadPoolExecutor(3) as pool:
            for name, r in zip(names, pool.map(run, names)):
                print(f"{name}:")
                print("".join(f"  {line}\n" for line in r.stdout.splitlines() if line.startswith("PASS")), end="")
                if r.returncode:
                    failed = True
                    print(f"  exit {r.returncode}\n{r.stderr[-6000:]}")
        raise SystemExit(failed)


if __name__ == "__main__":
    main()
