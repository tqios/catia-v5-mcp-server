"""Offline tests: file writes and closes must never open a blocking CATIA dialog.

CATIA asks "overwrite?" when a file exists and "save changes?" when a modified
document is closed. Both dialogs are modal, so the single CATIA worker thread
stops until someone clicks. The tools now check first, fail with a typed error,
and only suppress the dialog when the caller asked for the destructive outcome.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest

from catia_mcp.connection import CATIAConnection
from catia_mcp.server import CATIAMCPServer
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.export import ExportTools


class FakeApp:
    def __init__(self) -> None:
        self.DisplayFileAlerts = True


class FakeConnection(CATIAConnection):
    def __init__(self, doc, viewer=None) -> None:
        super().__init__()
        self.app = FakeApp()
        self._doc, self._viewer = doc, viewer

    def ensure_connected(self) -> None:  # type: ignore[override]
        return None

    @property
    def active_document(self):  # type: ignore[override]
        return self._doc

    @property
    def active_window(self):  # type: ignore[override]
        return SimpleNamespace(ActiveViewer=self._viewer)


class FakeDoc:
    """Records the DisplayFileAlerts value at the moment each COM call happens."""

    def __init__(self, app_ref: list, *, full_name: str, saved: bool = True) -> None:
        self._app_ref = app_ref
        self.Name = "Part1.CATPart"
        self.FullName = full_name
        self.Saved = saved
        self.calls: list[tuple] = []
        self.fail_with: Exception | None = None

    def _record(self, what: str, *args) -> None:
        self.calls.append((what, *args, self._app_ref[0].DisplayFileAlerts))
        if self.fail_with:
            raise self.fail_with

    def ExportData(self, path, fmt):
        self._record("ExportData", path)
        with open(path, "w") as handle:
            handle.write("new")

    def SaveAs(self, path):
        self._record("SaveAs", path)

    def Save(self):
        self._record("Save")

    def Close(self):
        self._record("Close")


def make(tmp_path, *, saved=True, saved_on_disk=True):
    app_ref: list = [None]
    full_name = str(tmp_path / "Part1.CATPart") if saved_on_disk else "Part1.CATPart"
    doc = FakeDoc(app_ref, full_name=full_name, saved=saved)
    captured: list[str] = []
    viewer = SimpleNamespace(
        CaptureToFile=lambda fmt, path: (
            captured.append(path),
            app_ref[0].DisplayFileAlerts,
            open(path, "w").write("img"),
        )
    )
    conn = FakeConnection(doc, viewer)
    app_ref[0] = conn.app
    return conn, doc, captured


# ---------------------------------------------------------------- export
def test_export_to_a_new_file_leaves_alerts_alone(tmp_path):
    conn, doc, _ = make(tmp_path)
    target = tmp_path / "out" / "part.stl"

    ExportTools(conn).execute("catia_export", {"file_path": str(target)})

    assert doc.calls == [("ExportData", str(target), True)]
    assert target.read_text() == "new"


def test_export_over_an_existing_file_is_refused_without_calling_catia(tmp_path):
    conn, doc, _ = make(tmp_path)
    target = tmp_path / "part.stl"
    target.write_text("precious")

    with pytest.raises(FileExistsError, match="overwrite=true"):
        ExportTools(conn).execute("catia_export", {"file_path": str(target)})

    assert doc.calls == []
    assert target.read_text() == "precious"


def test_export_overwrite_turns_alerts_off_only_for_the_call(tmp_path):
    conn, doc, _ = make(tmp_path)
    target = tmp_path / "part.stl"
    target.write_text("old")

    ExportTools(conn).execute("catia_export", {"file_path": str(target), "overwrite": True})

    assert doc.calls == [("ExportData", str(target), False)]  # alerts were off during the call
    assert conn.app.DisplayFileAlerts is True  # and are back on afterwards
    assert target.read_text() == "new"


def test_alerts_are_restored_even_when_the_export_fails(tmp_path):
    conn, doc, _ = make(tmp_path)
    target = tmp_path / "part.stl"
    target.write_text("old")
    doc.fail_with = RuntimeError("COM exploded")

    with pytest.raises(RuntimeError, match="COM exploded"):
        ExportTools(conn).execute("catia_export", {"file_path": str(target), "overwrite": True})

    assert conn.app.DisplayFileAlerts is True


def test_screenshot_checks_the_path_it_will_really_write(tmp_path):
    conn, _, captured = make(tmp_path)
    (tmp_path / "shot.jpg").write_text("precious")

    # A .png request is saved as .jpg, so that is the file that must not be replaced.
    with pytest.raises(FileExistsError):
        ExportTools(conn).execute("catia_screenshot", {"file_path": str(tmp_path / "shot.png")})
    assert captured == []

    ExportTools(conn).execute(
        "catia_screenshot", {"file_path": str(tmp_path / "shot.png"), "overwrite": True}
    )
    assert captured == [str(tmp_path / "shot.jpg")]


# ---------------------------------------------------------------- save
def test_save_as_onto_an_existing_file_needs_overwrite(tmp_path):
    conn, doc, _ = make(tmp_path)
    target = tmp_path / "taken.CATPart"
    target.write_text("precious")

    with pytest.raises(FileExistsError):
        DocumentTools(conn).execute("catia_save_document", {"file_path": str(target)})
    assert doc.calls == []

    DocumentTools(conn).execute(
        "catia_save_document", {"file_path": str(target), "overwrite": True}
    )
    assert doc.calls == [("SaveAs", str(target), False)]
    assert conn.app.DisplayFileAlerts is True


def test_plain_save_of_a_never_saved_document_asks_for_a_path(tmp_path):
    conn, doc, _ = make(tmp_path, saved_on_disk=False)

    with pytest.raises(RuntimeError, match="never been saved"):
        DocumentTools(conn).execute("catia_save_document", {})
    assert doc.calls == []  # CATIA's own Save As dialog was never triggered


def test_plain_save_of_a_saved_document_just_saves(tmp_path):
    conn, doc, _ = make(tmp_path)
    DocumentTools(conn).execute("catia_save_document", {})
    assert doc.calls == [("Save", True)]


# ---------------------------------------------------------------- close
def test_closing_a_modified_document_is_refused_until_told_what_to_do(tmp_path):
    from catia_mcp.connection import UnsavedChangesError

    conn, doc, _ = make(tmp_path, saved=False)

    with pytest.raises(UnsavedChangesError, match="unsaved changes"):
        DocumentTools(conn).execute("catia_close_document", {})
    assert doc.calls == []  # not closed, no dialog


def test_discarding_changes_closes_without_the_save_dialog(tmp_path):
    conn, doc, _ = make(tmp_path, saved=False)

    message = DocumentTools(conn).execute("catia_close_document", {"discard_changes": True})

    assert doc.calls == [("Close", False)]
    assert conn.app.DisplayFileAlerts is True
    assert "discarded" in message


def test_save_then_close_saves_first(tmp_path):
    conn, doc, _ = make(tmp_path, saved=False)

    DocumentTools(conn).execute("catia_close_document", {"save": True})

    assert [call[0] for call in doc.calls] == ["Save", "Close"]


def test_save_before_close_of_a_never_saved_document_is_refused(tmp_path):
    conn, doc, _ = make(tmp_path, saved=False, saved_on_disk=False)

    with pytest.raises(RuntimeError, match="never been saved"):
        DocumentTools(conn).execute("catia_close_document", {"save": True})
    assert doc.calls == []


def test_an_unmodified_document_closes_normally(tmp_path):
    conn, doc, _ = make(tmp_path, saved=True)
    DocumentTools(conn).execute("catia_close_document", {})
    assert doc.calls == [("Close", True)]


# ---------------------------------------------------------------- server codes
@pytest.mark.parametrize(
    ("error", "code"),
    [
        (FileExistsError("exists"), "FILE_EXISTS"),
        (RuntimeError("other"), "COM_ERROR"),
    ],
)
def test_server_reports_typed_codes_and_says_nothing_was_modified(monkeypatch, error, code):
    async def run():
        server = CATIAMCPServer()
        monkeypatch.setattr(server.connection, "ensure_connected", lambda: None)

        def execute(name, arguments):
            raise error

        monkeypatch.setattr(server.export_tools, "execute", execute)
        try:
            return await server.call_tool("catia_export", {"file_path": "x.stl"})
        finally:
            await server.close()

    result = asyncio.run(run())
    data = result.structuredContent
    assert result.isError is True and data["code"] == code
    # A refused overwrite changed nothing; an unknown COM failure cannot say so.
    assert data["effects"]["modified"] is (False if code == "FILE_EXISTS" else None)


def test_server_reports_unsaved_changes(monkeypatch):
    from catia_mcp.connection import UnsavedChangesError

    async def run():
        server = CATIAMCPServer()
        monkeypatch.setattr(server.connection, "ensure_connected", lambda: None)

        def execute(name, arguments):
            raise UnsavedChangesError("has unsaved changes")

        monkeypatch.setattr(server.document_tools, "execute", execute)
        try:
            return await server.call_tool("catia_close_document", {})
        finally:
            await server.close()

    data = asyncio.run(run()).structuredContent
    assert data["code"] == "UNSAVED_CHANGES" and data["effects"]["modified"] is False


# ---------------------------------------------------------------- open
class FakeDocuments:
    def __init__(self, docs: list) -> None:
        self._docs = docs
        self.opened: list[str] = []

    @property
    def Count(self) -> int:
        return len(self._docs)

    def Item(self, index: int):
        return self._docs[index - 1]

    def Open(self, path: str):
        self.opened.append(path)
        return SimpleNamespace(Name=path.replace("\\", "/").rsplit("/", 1)[-1])


def open_doc_fixture(tmp_path, *, already_open: bool, saved: bool = True):
    target = tmp_path / "Part_A.CATPart"
    target.write_text("x")
    activated: list[str] = []
    docs = []
    if already_open:
        docs.append(SimpleNamespace(
            Name="Part_A.CATPart", FullName=str(target), Saved=saved,
            Activate=lambda: activated.append("Part_A.CATPart"),
        ))
    # a never-saved document has no folder in its FullName; it must not be mistaken for the file
    docs.append(SimpleNamespace(Name="Part1.CATPart", FullName="Part1.CATPart", Saved=False,
                                Activate=lambda: activated.append("Part1.CATPart")))
    conn = FakeConnection(doc=None)
    conn.app.Documents = FakeDocuments(docs)
    return conn, target, activated


def test_opening_an_already_open_file_activates_it_without_reopening(tmp_path):
    conn, target, activated = open_doc_fixture(tmp_path, already_open=True)
    # the same file spelled differently (forward slashes, other case on Windows)
    spelled = str(target).replace("\\", "/")
    if os.name == "nt":
        spelled = spelled.upper()

    message = DocumentTools(conn).execute("catia_open_document", {"file_path": spelled})

    assert conn.app.Documents.opened == []  # CATIA's "reopen?" dialog was never triggered
    assert activated == ["Part_A.CATPart"]
    assert "already open" in message and "not reloaded" in message


def test_already_open_with_unsaved_changes_says_they_were_kept(tmp_path):
    conn, target, activated = open_doc_fixture(tmp_path, already_open=True, saved=False)

    message = DocumentTools(conn).execute("catia_open_document", {"file_path": str(target)})

    assert "unsaved changes, which were kept" in message
    assert conn.app.Documents.opened == []


def test_a_file_that_is_not_open_is_opened_normally(tmp_path):
    conn, target, activated = open_doc_fixture(tmp_path, already_open=False)

    message = DocumentTools(conn).execute("catia_open_document", {"file_path": str(target)})

    assert conn.app.Documents.opened == [str(target)]
    assert activated == [] and message.startswith("Opened document")


def test_a_missing_file_is_reported_without_calling_catia(tmp_path):
    conn, _, _ = open_doc_fixture(tmp_path, already_open=False)

    with pytest.raises(FileNotFoundError, match="does not exist"):
        DocumentTools(conn).execute("catia_open_document", {"file_path": str(tmp_path / "nope.CATPart")})
    assert conn.app.Documents.opened == []


def test_server_reports_file_not_found_as_untouched(monkeypatch):
    async def run():
        server = CATIAMCPServer()
        monkeypatch.setattr(server.connection, "ensure_connected", lambda: None)

        def execute(name, arguments):
            raise FileNotFoundError("missing")

        monkeypatch.setattr(server.document_tools, "execute", execute)
        try:
            return await server.call_tool("catia_open_document", {"file_path": "x.CATPart"})
        finally:
            await server.close()

    data = asyncio.run(run()).structuredContent
    assert data["code"] == "FILE_NOT_FOUND" and data["effects"]["modified"] is False
