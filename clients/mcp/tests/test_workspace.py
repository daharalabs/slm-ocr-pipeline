"""Confinement to the workspace (C139), and the size and type checks (C140)."""

import os
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from mcp_files import CANARY, PDF, Layout, lay_out, link
from slm_ocr_mcp.refusal import RefusedError
from slm_ocr_mcp.workspace import DOCUMENT_LIMIT, Workspace

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@pytest.fixture
def layout(tmp_path: Path) -> Layout:
    return lay_out(tmp_path)


def read(layout: Layout, file_path: str) -> bytes:
    return Workspace(str(layout.root)).read(file_path)


def refusal(layout: Layout, file_path: str) -> str:
    """What the refusal of ``file_path`` says: it names the path as given, and
    nothing of what lies outside the workspace."""
    with pytest.raises(RefusedError) as refused:
        read(layout, file_path)
    message = str(refused.value)
    assert "canary" not in message
    if str(layout.outside) not in file_path:
        assert str(layout.outside) not in message
    return message


@pytest.mark.parametrize(
    "file_path",
    [
        "inside.pdf",
        "./inside.pdf",
        "nested/deep/doc.pdf",
        "nested/../inside.pdf",
        "nested/deep/../../inside.pdf",
    ],
)
def test_a_relative_path_that_stays_inside_is_read(
    layout: Layout, file_path: str
) -> None:
    assert read(layout, file_path) == PDF


def test_a_link_inside_to_inside_is_followed(layout: Layout) -> None:
    link(layout.root / "to-file.pdf", "inside.pdf")
    link(layout.root / "to-folder", Path("nested") / "deep")

    assert read(layout, "to-file.pdf") == PDF
    assert read(layout, "to-folder/doc.pdf") == PDF


@pytest.mark.parametrize(
    "file_path",
    [
        "../outside/inside.pdf",
        "../outside/nested/deep/doc.pdf",
        "nested/../../outside/inside.pdf",
        # Refused alike whether the file is there, so it tells nothing.
        "../outside/no-such-file.pdf",
        "..",
    ],
)
def test_dots_that_lead_outside_are_refused(layout: Layout, file_path: str) -> None:
    assert refusal(layout, file_path) == f"{file_path} is outside the workspace"


def test_an_absolute_path_is_refused_even_of_a_file_inside(layout: Layout) -> None:
    for file_path in (str(layout.root / "inside.pdf"), str(layout.outside), "/"):
        assert "is not relative" in refusal(layout, file_path)


@pytest.mark.parametrize(
    ("file_path", "message"),
    [("", "the path is empty"), ("inside.pdf\0x", "has a character")],
)
def test_an_empty_path_and_a_nul_byte_are_refused(
    layout: Layout, file_path: str, message: str
) -> None:
    assert message in refusal(layout, file_path)


def test_a_link_to_a_file_outside_is_refused(layout: Layout) -> None:
    link(layout.root / "to-outside.pdf", layout.outside / "inside.pdf")

    assert refusal(layout, "to-outside.pdf") == (
        "to-outside.pdf is outside the workspace"
    )


def test_a_link_to_a_folder_outside_is_refused(layout: Layout) -> None:
    link(layout.root / "out", layout.outside)

    for file_path in ("out/inside.pdf", "out/nested/deep/doc.pdf", "out"):
        assert refusal(layout, file_path) == f"{file_path} is outside the workspace"


def test_a_relative_link_that_leads_outside_is_refused(layout: Layout) -> None:
    link(layout.root / "nested" / "up.pdf", Path("..", "..", "outside", "inside.pdf"))

    assert "is outside the workspace" in refusal(layout, "nested/up.pdf")


def test_a_link_that_leads_to_itself_is_refused(layout: Layout) -> None:
    link(layout.root / "loop.pdf", "loop.pdf")

    assert "loop.pdf" in refusal(layout, "loop.pdf")


def test_a_hard_link_to_a_file_outside_is_refused(layout: Layout) -> None:
    os.link(layout.outside / "inside.pdf", layout.root / "hard.pdf")

    assert refusal(layout, "hard.pdf") == (
        "hard.pdf has more than one hard link: copy it into the workspace"
    )


def _removed(name: Path) -> Callable[[Path], None]:
    """Remove ``name`` while the file it named is open, so that a hard link
    outside has one name again when the open file is checked."""

    def remove(_: Path) -> None:
        if sys.platform == "win32":
            # The open shares no delete access, so Windows keeps the name.
            with pytest.raises(PermissionError):
                name.unlink()
        else:
            name.unlink()

    return remove


def test_a_hard_link_whose_name_is_removed_after_the_open_is_refused(
    layout: Layout,
) -> None:
    os.link(layout.outside / "inside.pdf", layout.root / "hard.pdf")
    workspace = Workspace(
        str(layout.root), after_open=_removed(layout.root / "hard.pdf")
    )

    with pytest.raises(RefusedError, match=r"^hard\.pdf has more than one hard link"):
        workspace.read("hard.pdf")


def _replaced_as_it_is_opened(
    monkeypatch: pytest.MonkeyPatch, name: Path, spare: Path
) -> None:
    """Put ``spare`` at ``name`` between the look at it and its open."""
    opened = os.open

    def swapping(
        path: str | Path, flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        if Path(path).name == name.name:
            spare.replace(name)
        return opened(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", swapping)


def test_a_file_replaced_by_another_as_it_is_opened_is_refused(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    spare = layout.root / "spare"
    spare.write_bytes(PDF)
    workspace = Workspace(str(layout.root))
    _replaced_as_it_is_opened(monkeypatch, layout.root / "inside.pdf", spare)

    with pytest.raises(RefusedError, match=r"^inside\.pdf changed while it was"):
        workspace.read("inside.pdf")
    # The swap was made.
    assert not spare.exists()


def test_a_hard_link_put_at_the_name_as_it_is_opened_is_refused(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The name is an ordinary file when it is looked at, a hard link to a file
    # outside when it is opened, and gone when the open file is checked.
    spare = layout.root / "spare"
    os.link(layout.outside / "inside.pdf", spare)
    workspace = Workspace(
        str(layout.root), after_open=_removed(layout.root / "inside.pdf")
    )
    _replaced_as_it_is_opened(monkeypatch, layout.root / "inside.pdf", spare)
    # Windows keeps the name, so there the open file still has two.
    refused = (
        "has more than one hard link"
        if sys.platform == "win32"
        else "changed while it was being opened"
    )

    with pytest.raises(RefusedError, match=rf"^inside\.pdf {refused}"):
        workspace.read("inside.pdf")
    # The swap was made.
    assert not spare.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows' names stay, open")
def test_a_file_given_another_name_and_losing_it_as_it_is_read_is_refused(
    layout: Layout,
) -> None:
    def link_and_unlink(path: Path) -> None:
        os.link(path, layout.outside / "other")
        (layout.outside / "other").unlink()

    workspace = Workspace(str(layout.root), after_open=link_and_unlink)
    # Past the step of the system's clock for file times, a few milliseconds.
    time.sleep(0.05)

    with pytest.raises(RefusedError, match=r"^inside\.pdf changed while it was"):
        workspace.read("inside.pdf")


@pytest.mark.parametrize("folder", ["", "nested"])
def test_a_directory_is_refused(layout: Layout, folder: str) -> None:
    assert (folder or ".") in refusal(layout, folder or ".")


def test_a_missing_file_is_refused(layout: Layout) -> None:
    assert refusal(layout, "none.pdf") == "none.pdf: no such file in the workspace"


def test_a_file_used_as_a_folder_is_refused(layout: Layout) -> None:
    assert "inside.pdf/x" in refusal(layout, "inside.pdf/x")


def test_a_name_too_long_to_open_is_refused(layout: Layout) -> None:
    assert "a" * 5000 in refusal(layout, "a" * 5000)


def test_a_path_that_is_not_text_is_refused(layout: Layout) -> None:
    assert refusal(layout, "\ud800.pdf").startswith(r"'\ud800.pdf'")


def test_a_path_that_does_not_print_is_shown_escaped(layout: Layout) -> None:
    message = refusal(layout, "one\ntwo.pdf")

    assert "\n" not in message
    assert r"'one\ntwo.pdf'" in message


def test_a_file_the_system_calls_a_device_is_refused(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows lets no device be in a folder, so the system's answer stands in.
    def device(descriptor: int) -> os.stat_result:
        return os.stat_result((stat.S_IFCHR, 0, 0, 1, 0, 0, 0, 0, 0, 0))

    monkeypatch.setattr(os, "fstat", device)

    with pytest.raises(RefusedError, match=r"^inside\.pdf is not a regular file$"):
        read(layout, "inside.pdf")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' opener")
def test_a_folder_that_windows_cannot_open_is_an_error(tmp_path: Path) -> None:
    if sys.platform == "win32":
        from slm_ocr_mcp._open_windows import Opener

        with pytest.raises(OSError, match="cannot find"):
            Opener(tmp_path / "none")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no FIFO here")
def test_a_fifo_is_refused_without_waiting_for_a_writer(layout: Layout) -> None:
    if sys.platform != "win32":
        os.mkfifo(layout.root / "pipe.pdf")

    assert refusal(layout, "pipe.pdf") == "pipe.pdf is not a regular file"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX's device directory")
def test_a_device_is_refused() -> None:
    # No device can be made in a workspace without privileges, so the workspace
    # is the directory of devices.
    with pytest.raises(RefusedError, match=r"^null is not a regular file$"):
        Workspace("/dev").read("null")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' names")
@pytest.mark.parametrize(
    "file_path",
    [
        "C:inside.pdf",
        "C:\\Windows\\win.ini",
        "\\Windows\\win.ini",
        "\\\\server\\share\\doc.pdf",
        "\\\\?\\C:\\Windows\\win.ini",
        "inside.pdf:stream",
        "inside.pdf::$DATA",
        "nested:x/deep/doc.pdf",
        "NUL",
        "CON",
    ],
)
def test_a_drive_a_share_a_stream_and_a_device_of_windows_are_refused(
    layout: Layout, file_path: str
) -> None:
    refusal(layout, file_path)


def _swapped(at: Path, outside: Path) -> Callable[[Path], None]:
    """Replace what is at ``at`` with a link to ``outside``, once."""

    def swap(_: Path) -> None:
        at.rename(at.with_name(at.name + ".moved"))
        link(at, outside)

    return swap


@pytest.mark.parametrize(
    "swapped",
    ["nested", "nested/deep", "nested/deep/doc.pdf"],
)
def test_a_component_swapped_for_a_link_outside_before_the_open_is_refused(
    layout: Layout, swapped: str
) -> None:
    workspace = Workspace(
        str(layout.root),
        before_open=_swapped(layout.root / swapped, layout.outside / swapped),
    )

    with pytest.raises(RefusedError) as refused:
        workspace.read("nested/deep/doc.pdf")

    # The swap was made, and the link leads to the file outside.
    assert (layout.root / "nested" / "deep" / "doc.pdf").read_bytes() == CANARY
    message = str(refused.value)
    assert message.startswith("nested/deep/doc.pdf could not be opened")
    assert str(layout.outside) not in message


def test_the_workspace_replaced_by_a_link_outside_is_refused(layout: Layout) -> None:
    workspace = Workspace(str(layout.root))
    layout.root.rename(layout.root.with_name("moved"))
    link(layout.root, layout.outside)

    with pytest.raises(RefusedError, match="outside the workspace"):
        workspace.read("inside.pdf")


def test_a_workspace_that_is_a_link_is_the_folder_it_leads_to(layout: Layout) -> None:
    alias = layout.root.with_name("alias")
    link(alias, layout.root)

    assert Workspace(str(alias)).read("inside.pdf") == PDF


@pytest.mark.parametrize("directory", [".", "relative/folder", ""])
def test_a_relative_workspace_is_refused(directory: str) -> None:
    with pytest.raises(ValueError, match="is not an absolute path"):
        Workspace(directory)


def test_a_workspace_that_is_no_folder_is_refused(layout: Layout) -> None:
    for directory in (layout.root / "none", layout.root / "inside.pdf"):
        with pytest.raises(ValueError, match="does not name a directory"):
            Workspace(str(directory))


@pytest.mark.parametrize("content", [PDF, PNG_SIGNATURE + b"x", b"\xff\xd8\xffx"])
def test_a_pdf_a_png_and_a_jpeg_are_read(layout: Layout, content: bytes) -> None:
    # The name says nothing: only the first bytes do.
    (layout.root / "document.txt").write_bytes(content)

    assert read(layout, "document.txt") == content


@pytest.mark.parametrize(
    "content", [b"", b"plain text", b"GIF89a", b" %PDF-1.7", b"%PDF"]
)
def test_a_file_of_another_type_is_refused(layout: Layout, content: bytes) -> None:
    (layout.root / "other.pdf").write_bytes(content)

    assert "is not a PDF, a PNG or a JPEG" in refusal(layout, "other.pdf")


def test_a_file_of_exactly_the_limit_is_read(layout: Layout) -> None:
    content = b"%PDF-".ljust(DOCUMENT_LIMIT, b" ")
    (layout.root / "limit.pdf").write_bytes(content)

    assert read(layout, "limit.pdf") == content


def test_a_file_over_the_limit_is_refused(layout: Layout) -> None:
    (layout.root / "large.pdf").write_bytes(b"%PDF-".ljust(DOCUMENT_LIMIT + 1, b" "))

    assert refusal(layout, "large.pdf") == (
        "large.pdf is over the limit of 10485760 bytes"
    )


def test_a_file_that_grows_after_its_size_is_read_is_refused(layout: Layout) -> None:
    def grow(path: Path) -> None:
        with path.open("ab") as file:
            file.write(b" " * DOCUMENT_LIMIT)

    workspace = Workspace(str(layout.root), before_read=grow)

    with pytest.raises(RefusedError, match=r"^inside\.pdf is over the limit"):
        workspace.read("inside.pdf")
