"""Static checks of Dockerfile.gpu. Nothing here builds it: there is no Docker or GPU here.

Only the operator's smoke test on the Spark (docs/deploy.md section 7) shows that the image
builds and transcribes. These tests pin the text as tightly as text allows.
"""

import re
import tomllib
from pathlib import Path

from tests.doc_helpers import ROOT
from tests.dockerfile_helpers import (
    PINNED_IMAGE,
    external_froms,
    froms,
    instructions,
    logical_lines,
    stage_bases,
    stage_chain,
    stage_lines,
)

TEXT = (ROOT / "Dockerfile.gpu").read_text()
CPU_TEXT = (ROOT / "Dockerfile").read_text()
LINES = logical_lines(TEXT)
RUNS = instructions(TEXT, "RUN")
CT2 = stage_lines(TEXT, "ct2")
BUILD = stage_lines(TEXT, "build")
RUNTIME = stage_lines(TEXT, "runtime")
CTRANSLATE2_ROOT = "/opt/ctranslate2"


def _first_from_index() -> int:
    return next(i for i, line in enumerate(TEXT.splitlines()) if line.startswith("FROM "))


def _configure() -> str:
    [line] = [r for r in RUNS if "cmake -S" in r]
    return line


def _swap() -> str:
    [line] = [r for r in RUNS if "--reinstall" in r]
    return line


def _swap_run_index() -> int:
    return LINES.index(_swap())


def _uv_words(line: str) -> bool:
    return re.search(r"\buv\b", line) is not None


def test_gpu_cmake_flags() -> None:
    configure = _configure()
    for flag in (
        "-DCMAKE_BUILD_TYPE=Release",
        "-DWITH_CUDA=ON",
        "-DWITH_CUDNN=ON",
        "-DCUDA_DYNAMIC_LOADING=ON",
        "-DWITH_MKL=OFF",
        "-DWITH_OPENBLAS=ON",
        "-DWITH_RUY=ON",
        "-DOPENMP_RUNTIME=COMP",
        f"-DCMAKE_INSTALL_PREFIX={CTRANSLATE2_ROOT}",
    ):
        assert flag in configure.split(), flag
    assert "cmake --build" in configure
    assert "--target install" in configure
    assert (
        'git clone --depth 1 --branch "${CT2_VERSION}" --recursive '
        "https://github.com/OpenNMT/CTranslate2"
    ) in configure


def test_gpu_cuda_arch_from_build_arg() -> None:
    configure = _configure()
    assert '-DCMAKE_CUDA_ARCHITECTURES="${CUDA_ARCH}"' in configure
    assert re.findall(r"CMAKE_CUDA_ARCHITECTURES\S*", TEXT) == [
        'CMAKE_CUDA_ARCHITECTURES="${CUDA_ARCH}"'
    ]
    assert "ARG CUDA_ARCH=121" in LINES[: LINES.index(CT2[0])]
    assert CT2.index("ARG CUDA_ARCH") < CT2.index(configure)


def _locked_ctranslate2() -> str:
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    [version] = [p["version"] for p in lock["package"] if p["name"] == "ctranslate2"]
    return str(version)


def test_gpu_ct2_version_matches_lock() -> None:
    before_first_stage = LINES[: LINES.index(next(x for x in LINES if x.startswith("FROM ")))]
    assert f"ARG CT2_VERSION=v{_locked_ctranslate2()}" in before_first_stage
    assert "ARG CT2_VERSION" in CT2
    assert "ARG CT2_VERSION" in RUNTIME
    assert CT2.index("ARG CT2_VERSION") < CT2.index(_configure())


def test_gpu_attribution() -> None:
    lines = TEXT.splitlines()
    head = lines[: _first_from_index()]
    first = "# CUDA CTranslate2 build adapted from earshot (https://github.com/rappdw/earshot,"
    second = "# docker/Dockerfile), MIT License, Copyright (c) 2026 Dan Rapp."
    assert head.index(first) + 1 == head.index(second)


def test_gpu_licence_note() -> None:
    comments = " ".join(
        line.lstrip("# ")
        for line in TEXT.splitlines()[: _first_from_index()]
        if line.startswith("#")
    ).lower()
    assert "nvidia" in comments
    assert "do not publish" in comments


def test_gpu_no_pip() -> None:
    for line in LINES:
        for match in re.finditer(r"(?:pip3?|-m pip)\s+install", line):
            assert line[: match.start()].rstrip().endswith("uv"), line


def _uv_pip_parts(stage: list[str]) -> list[str]:
    runs = [x for x in stage if x.startswith("RUN ") and "uv pip install" in x]
    assert len(runs) == 1
    return [p.strip() for p in runs[0].split("&&") if "uv pip install" in p]


def test_gpu_uv_pip_installs() -> None:
    build_venv = (
        "uv pip install --python /opt/ct2-build/bin/python "
        "-r /tmp/ct2/python/install_requirements.txt"
    )
    swap = (
        "RUN --mount=type=cache,target=/root/.cache/uv "
        "uv pip install --python /app/.venv/bin/python --no-deps --reinstall "
        "/tmp/ct2-wheel/ctranslate2-*.whl"
    )
    assert _uv_pip_parts(CT2) == [build_venv]
    assert [" ".join(x.split()) for x in BUILD if "uv pip install" in x] == [swap]
    for part in [build_venv, swap]:
        assert not re.search(r"\bctranslate2[=<>~ ]", part.replace("ctranslate2-*.whl", ""))


def test_gpu_python_matches_cpu_image() -> None:
    [cpu_python] = {
        i.split(":", 1)[1].split("-", 1)[0] for i, _ in froms(CPU_TEXT) if i.startswith("python:")
    }
    assert cpu_python == "3.13.18"
    project = (ROOT / ".python-version").read_text().strip()
    assert cpu_python.startswith(project + ".")
    env = " ".join(instructions(TEXT, "ENV"))
    assert f"UV_PYTHON={cpu_python}" in env.split()
    assert f"RUN uv python install {cpu_python}" in LINES
    assert "UV_PYTHON_PREFERENCE=only-managed" in env.split()
    assert "UV_PYTHON_DOWNLOADS=manual" in env.split()


def test_gpu_bindings_build() -> None:
    run = _configure()
    assert f"CTRANSLATE2_ROOT={CTRANSLATE2_ROOT} uv build --wheel --no-build-isolation" in run
    assert "--python /opt/ct2-build/bin/python" in run
    assert "--out-dir /opt/ct2-wheel" in run
    assert (
        run.index("uv venv /opt/ct2-build")
        < run.index("-r /tmp/ct2/python/install_requirements.txt")
        < run.index("uv build")
    )


def test_gpu_venv_from_lock() -> None:
    syncs = [r for r in RUNS if "uv sync" in r]
    assert len(syncs) == 2
    for sync in syncs:
        for flag in ("--locked", "--no-dev", "--extra transcribe", "--extra youtube"):
            assert flag in sync, (flag, sync)
    assert "--no-editable" in syncs[-1]
    assert "UV_PROJECT_ENVIRONMENT=/app/.venv" in " ".join(instructions(TEXT, "ENV")).split()
    assert "EXTRAS" not in TEXT


def test_gpu_swap_after_sync() -> None:
    syncs = [i for i, line in enumerate(LINES) if "uv sync" in line]
    assert syncs
    assert _swap_run_index() > max(syncs)


def test_gpu_swap_is_last_uv_command() -> None:
    swap = _swap()
    assert "uv" not in re.split(r"--reinstall\s+\S+", swap, maxsplit=1)[1].split()
    for line in LINES[_swap_run_index() + 1 :]:
        assert not _uv_words(line), line


def test_gpu_no_uv_after_swap() -> None:
    after = LINES[_swap_run_index() + 1 :]
    assert after
    for line in after:
        assert not _uv_words(line), line


def test_gpu_build_time_check() -> None:
    copies = [
        i
        for i, line in enumerate(RUNTIME)
        if line.startswith(("COPY --from=build", "COPY --from=ct2"))
    ]
    assert len(copies) == 3
    [check] = [
        line for line in RUNTIME if "/app/.venv/bin/python -c" in line and "ctranslate2" in line
    ]
    assert RUNTIME.index(check) > max(copies)
    assert RUNTIME.index(check) < RUNTIME.index(next(x for x in RUNTIME if x.startswith("USER")))
    for needle in (
        "import sys, ctranslate2, faster_whisper",
        "BatchedInferencePipeline",
        "__version__",
        "/app/.venv/",
        "/proc/self/maps",
        "/opt/ctranslate2/lib/",
    ):
        assert needle in check, needle
    assert check.rstrip().endswith('"$CT2_VERSION"')


def test_gpu_youtube_build_time_check() -> None:
    """The runtime stage runs the venv's Deno and imports yt-dlp: no network, no uv."""
    copies = [
        i
        for i, line in enumerate(RUNTIME)
        if line.startswith(("COPY --from=build", "COPY --from=ct2"))
    ]
    [check] = [line for line in RUNTIME if "/app/.venv/bin/deno --version" in line]
    assert check.startswith("RUN ")
    assert "import yt_dlp, yt_dlp_ejs" in check
    assert RUNTIME.index(check) > max(copies)
    assert RUNTIME.index(check) < RUNTIME.index(next(x for x in RUNTIME if x.startswith("USER")))
    assert not _uv_words(check)


def test_gpu_runtime_has_no_uv() -> None:
    assert not any("COPY --from=uv" in line for line in RUNTIME)
    for line in RUNTIME:
        assert not _uv_words(line), line


def test_gpu_images_pinned() -> None:
    images = external_froms(TEXT)
    assert len(images) == 3
    for image in images:
        assert PINNED_IMAGE.match(image), image
    [uv] = [i for i in images if "astral-sh/uv" in i]
    [cpu_uv] = [i for i in external_froms(CPU_TEXT) if "astral-sh/uv" in i]
    assert uv == cpu_uv


def test_gpu_cuda_bases() -> None:
    cuda = [(i, s) for i, s in froms(TEXT) if i.startswith("nvidia/cuda:")]
    assert [s for _, s in cuda] == ["devel", "runtime"]
    tags = [i.split(":", 1)[1].split("@", 1)[0] for i, _ in cuda]
    versions = {tuple(int(n) for n in t.split("-", 1)[0].split(".")) for t in tags}
    assert len(versions) == 1
    assert versions.pop() >= (12, 9)
    assert tags[0].endswith("-cudnn-devel-ubuntu24.04")
    assert tags[1].endswith("-cudnn-runtime-ubuntu24.04")
    assert [s for _, s in froms(TEXT)] == ["uv", "devel", "ct2", "build", "runtime"]


def test_gpu_runtime_libs() -> None:
    joined = " ".join(RUNTIME)
    assert "libopenblas0-pthread" in joined
    assert "libgomp1" in joined
    for stage, source in (
        ("build", "/opt/python"),
        ("ct2", "/opt/ctranslate2/lib"),
        ("build", "/app/.venv"),
    ):
        assert f"COPY --from={stage} {source} {source}" in RUNTIME
    assert "echo /opt/ctranslate2/lib > /etc/ld.so.conf.d/ctranslate2.conf" in joined
    assert "LD_LIBRARY_PATH=" not in TEXT
    assert "if id -u ubuntu >/dev/null 2>&1; then userdel --remove ubuntu; fi" in joined


def test_gpu_no_own_dockerignore() -> None:
    assert not Path(ROOT / "Dockerfile.gpu.dockerignore").exists()


def test_gpu_header_points_at_smoke_test() -> None:
    head = "\n".join(TEXT.splitlines()[: _first_from_index()])
    assert "docs/deploy.md" in head
    assert "never by CI" in head.replace("\n# ", " ")


def test_gpu_dockerfile_check_friendly() -> None:
    """The BuildKit checks `docker build --check` runs: ENV form, JSON exec form, stage case."""
    for line in instructions(TEXT, "ENV"):
        assert re.match(r"ENV [A-Za-z_]+=", line), line
    assert not re.search(r"<<-?\s*['\"]?\w+", TEXT), "heredocs break the line joiner"
    assert not TEXT.startswith("# syntax=")
    for line in instructions(TEXT, "FROM"):
        assert " AS " in line, line


def test_gpu_stages() -> None:
    assert [s for _, s in froms(TEXT)] == ["uv", "devel", "ct2", "build", "runtime"]
    bases = stage_bases(TEXT)
    assert bases["devel"].startswith("nvidia/cuda:")
    assert "-devel-" in bases["devel"]
    assert bases["ct2"] == "devel"
    assert bases["build"] == "devel"
    assert bases["runtime"].startswith("nvidia/cuda:")
    assert "-runtime-" in bases["runtime"]


def test_gpu_ct2_stage_reads_no_context() -> None:
    chain = stage_chain(TEXT, "ct2")
    assert chain == ["devel", "ct2"]
    for stage in chain:
        lines = stage_lines(TEXT, stage)
        for line in lines:
            word = line.split()[0].upper()
            assert word != "ADD", line
            if word == "COPY":
                assert line.startswith("COPY --from=uv "), line
            if word == "RUN":
                assert "type=bind" not in line, line
        args = [x for x in lines if x.split()[0].upper() == "ARG"]
        assert set(args) <= {"ARG CT2_VERSION", "ARG CUDA_ARCH"}
    assert "ARG CT2_VERSION" in stage_lines(TEXT, "ct2")
    assert "ARG CUDA_ARCH" in stage_lines(TEXT, "ct2")
    assert not [x for x in stage_lines(TEXT, "devel") if x.startswith("ARG ")]


def test_gpu_ct2_builds_library_and_wheel() -> None:
    assert _configure() in CT2
    [wheel] = [x for x in CT2 if "uv build --wheel" in x]
    assert "--out-dir /opt/ct2-wheel" in wheel
    assert "rm -rf /tmp/ct2 /opt/ct2-build" in wheel
    for stage in stage_chain(TEXT, "ct2"):
        for line in stage_lines(TEXT, stage):
            assert "/app/.venv" not in line.replace("UV_PROJECT_ENVIRONMENT=/app/.venv", ""), line
            assert "uv sync" not in line, line


def test_gpu_build_stage_takes_the_wheel() -> None:
    copy = "COPY --from=ct2 /opt/ct2-wheel /tmp/ct2-wheel"
    syncs = [i for i, x in enumerate(BUILD) if "uv sync" in x]
    assert BUILD.index(copy) > max(syncs)
    assert BUILD.index(copy) < BUILD.index(_swap())
    assert not [x for x in BUILD if x.startswith("ARG ")]
    assert not [x for x in BUILD if "git clone" in x or "cmake" in x]


def test_gpu_runtime_copies() -> None:
    assert [x for x in RUNTIME if x.startswith("COPY ")] == [
        "COPY --from=build /opt/python /opt/python",
        "COPY --from=ct2 /opt/ctranslate2/lib /opt/ctranslate2/lib",
        "COPY --from=build /app/.venv /app/.venv",
    ]


def test_gpu_nothing_after_swap_syncs() -> None:
    for line in LINES[_swap_run_index() + 1 :]:
        assert not re.search(r"\buv\s+(sync|run)\b", line), line
