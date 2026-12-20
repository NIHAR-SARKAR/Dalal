from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from dalal.core.ports import Risk, ToolInputError
from dalal.tools import BuiltinTools, builtin_tools


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


@pytest.fixture
def tools(root: Path) -> BuiltinTools:
    return builtin_tools(root)


async def run(tools: BuiltinTools, name: str, **args: Any) -> str:
    result = await tools.call(name, args)
    assert not result.is_error, result.content
    return result.content


def link(target: Path, at: Path) -> None:
    if sys.platform == "win32" and target.is_dir():
        import _winapi  # junctions need no special rights, unlike symlinks

        _winapi.CreateJunction(str(target), str(at))
        return
    try:
        at.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        pytest.skip("creating symlinks is not allowed here")


async def test_specs(tools: BuiltinTools) -> None:
    specs = {s.name: s for s in await tools.list_tools()}
    assert {n: s.risk for n, s in specs.items()} == {
        "read_file": Risk.READ,
        "write_file": Risk.WRITE,
        "edit_file": Risk.WRITE,
        "list_dir": Risk.READ,
        "search": Risk.READ,
        "shell": Risk.EXECUTE,
    }
    schema = specs["read_file"].input_schema
    assert schema["required"] == ["path"]
    assert schema["additionalProperties"] is False


@pytest.mark.parametrize(
    "args", [{}, {"path": 3}, {"path": "a", "extra": 1}, {"path": "a", "offset": 0}, {"path": " "}]
)
async def test_bad_arguments(tools: BuiltinTools, args: dict[str, Any]) -> None:
    with pytest.raises(ToolInputError):
        await tools.check("read_file", args)


async def test_read_pages(tools: BuiltinTools, root: Path) -> None:
    (root / "a.txt").write_bytes(b"one\r\ntwo\x0cstill two\r\nthree\r\n")
    assert await run(tools, "read_file", path="a.txt", offset=2) == "2\ttwo\x0cstill two\n3\tthree"
    first = await run(tools, "read_file", path="a.txt", limit=1)
    assert first == "1\tone\n[3 lines in total; continue with offset=2]"
    with pytest.raises(ToolInputError, match="past the end"):
        await tools.call("read_file", {"path": "a.txt", "offset": 9})


async def test_read_is_capped(tools: BuiltinTools, root: Path) -> None:
    (root / "big.txt").write_text("x" * 200 + "\n" + "y" * 90_000 + "\n" + "z" * 40_000)
    text = await run(tools, "read_file", path="big.txt")
    assert len(text) < 51_000
    assert "continue with offset=3" in text


@pytest.mark.parametrize("data", [b"a\0b", b"\xff\xfe\xfa"])
async def test_read_rejects_non_text(tools: BuiltinTools, root: Path, data: bytes) -> None:
    (root / "x").write_bytes(data)
    with pytest.raises(ToolInputError):
        await tools.call("read_file", {"path": "x"})


async def test_write_creates_folders_and_previews_a_diff(tools: BuiltinTools, root: Path) -> None:
    args = {"path": "new/dir/f.txt", "content": "héllo\n"}
    check = await tools.check("write_file", args)
    assert check.preview.kind == "diff"
    assert "+héllo" in check.preview.body
    assert not (root / "new").exists()
    await tools.call("write_file", args)
    assert (root / "new/dir/f.txt").read_bytes() == "héllo\n".encode()


async def test_edit_must_match_exactly_once(tools: BuiltinTools, root: Path) -> None:
    file = root / "f.py"
    file.write_text("a = 1\nb = 1\n")
    for old, problem in (("c", "not found"), ("= 1", "matches 2 places")):
        with pytest.raises(ToolInputError, match=problem):
            await tools.call("edit_file", {"path": "f.py", "old_text": old, "new_text": "x"})
    await run(tools, "edit_file", path="f.py", old_text="a = 1", new_text="a = 2")
    assert file.read_text() == "a = 2\nb = 1\n"
    await run(tools, "edit_file", path="f.py", old_text="b", new_text="c", replace_all=True)
    assert file.read_text() == "a = 2\nc = 1\n"


async def test_edit_keeps_crlf_and_bom(tools: BuiltinTools, root: Path) -> None:
    file = root / "w.txt"
    file.write_bytes(b"\xef\xbb\xbfone\r\ntwo\r\nthree\r\n")
    await run(tools, "edit_file", path="w.txt", old_text="one\ntwo", new_text="1\n2")
    assert file.read_bytes() == b"\xef\xbb\xbf1\r\n2\r\nthree\r\n"


async def test_edit_leaves_mixed_line_endings_alone(tools: BuiltinTools, root: Path) -> None:
    file = root / "m.txt"
    file.write_bytes(b"one\r\ntwo\nthree\n")
    await run(tools, "edit_file", path="m.txt", old_text="three", new_text="3")
    assert file.read_bytes() == b"one\r\ntwo\n3\n"


async def test_list_dir(tools: BuiltinTools, root: Path) -> None:
    (root / "sub").mkdir()
    (root / "a.txt").write_text("abc")
    assert await run(tools, "list_dir") == "sub/\na.txt (3)"
    assert "empty" in await run(tools, "list_dir", path="sub")


@pytest.mark.parametrize("name", ["read_file", "write_file", "edit_file", "list_dir", "search"])
@pytest.mark.parametrize("how", ["dotdot", "absolute"])
async def test_paths_outside_need_approval(
    tools: BuiltinTools, root: Path, name: str, how: str
) -> None:
    target = root.parent / "outside.txt"
    target.write_text("private")
    path = "../outside.txt" if how == "dotdot" else str(target)
    args: dict[str, Any] = {"path": path}
    if name == "write_file":
        args["content"] = "changed"
    if name == "edit_file":
        args |= {"old_text": "private", "new_text": "changed"}
    if name == "search":
        args["pattern"] = "private"
    check = await tools.check(name, args)
    assert check.outside_paths == {target.resolve()}
    if name != "search":
        assert "+changed" not in check.preview.body
    with pytest.raises(ToolInputError, match="outside"):
        await tools.call(name, args)
    assert target.read_text() == "private"
    if name != "list_dir":
        allowed = await tools.call(name, args, allowed_paths=check.outside_paths)
        assert not allowed.is_error


async def test_sibling_with_same_prefix_is_outside(tools: BuiltinTools, root: Path) -> None:
    check = await tools.check("read_file", {"path": f"../{root.name}-other/x"})
    assert check.outside_paths


async def test_symlinks_are_followed_before_checking(tools: BuiltinTools, root: Path) -> None:
    secret = root.parent / "secret"
    secret.mkdir()
    (secret / "s.txt").write_text("private")
    link(secret, root / "link")
    assert (await tools.check("read_file", {"path": "link/s.txt"})).outside_paths
    with pytest.raises(ToolInputError, match="outside"):
        await tools.call("write_file", {"path": "link/new.txt", "content": "x"})
    assert not (secret / "new.txt").exists()


async def test_link_swapped_after_the_check_is_refused(tools: BuiltinTools, root: Path) -> None:
    (root / "f.txt").write_text("fine")
    assert not (await tools.check("read_file", {"path": "f.txt"})).outside_paths
    secret = root.parent / "s.txt"
    secret.write_text("private")
    (root / "f.txt").unlink()
    link(secret, root / "f.txt")
    with pytest.raises(ToolInputError, match="outside"):
        await tools.call("read_file", {"path": "f.txt"})


@pytest.mark.skipif(os.name != "nt", reason="Windows paths")
@pytest.mark.parametrize("path", [r"\\host\share\x", "//host/share/x", r"\\?\C:\x", r"\\.\C:"])
async def test_network_paths_are_refused(tools: BuiltinTools, path: str) -> None:
    with pytest.raises(ToolInputError, match="network"):
        await tools.check("read_file", {"path": path})
