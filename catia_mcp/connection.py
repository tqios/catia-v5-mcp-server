"""CATIA V5 COM Connection Manager.

Manages the connection to CATIA V5 via Windows COM Automation API (win32com).
Supports connecting to a running instance or launching a new one.
"""

from __future__ import annotations

import contextlib
import logging
import os
from collections.abc import Iterator
from typing import Any

logger = logging.getLogger("catia_mcp")

# COM imports are deferred to runtime (Windows only)
try:
    import pythoncom
    import win32com.client

    HAS_COM = True
except ImportError:
    HAS_COM = False


def _is_part_body(obj: Any) -> bool:
    """Return True if *obj* looks like a CATIA Part Design Body."""
    try:
        return hasattr(obj, "Shapes")
    except Exception:
        return False


def _collection_contains_name(collection: Any, name: str) -> bool:
    """Return True if a 1-based CATIA COM collection contains an item named *name*."""
    if collection is None:
        return False
    try:
        count = collection.Count
    except Exception:
        return False
    for idx in range(1, count + 1):
        try:
            if collection.Item(idx).Name == name:
                return True
        except Exception:
            continue
    return False


def resolve_in_work_body(part: Any) -> Any | None:
    """Return the Part Design Body owning ``part.InWorkObject``, or None."""
    try:
        in_work = part.InWorkObject
    except Exception:
        return None
    if in_work is None:
        return None

    cur = in_work
    for _ in range(5):
        if cur is None or cur is part:
            break
        if _is_part_body(cur):
            return cur
        try:
            cur = cur.Parent
        except Exception:
            break

    try:
        name = in_work.Name
        bodies = part.Bodies
        for i in range(1, bodies.Count + 1):
            body = bodies.Item(i)
            for attr in ("Shapes", "Sketches"):
                if _collection_contains_name(getattr(body, attr, None), name):
                    return body
    except Exception:
        pass
    return None


class UnsavedChangesError(RuntimeError):
    """A document has unsaved changes and the caller did not say what to do with them."""


@contextlib.contextmanager
def file_alerts_off(app: Any) -> Iterator[None]:
    """Suppress CATIA's file dialogs (overwrite? save changes?) for one block.

    Those dialogs are modal: the single CATIA worker thread blocks on them until
    somebody clicks, so every other queued call waits too. The previous setting
    is always restored, also when the block raises.
    """
    previous = None
    try:
        previous = app.DisplayFileAlerts
        app.DisplayFileAlerts = False
    except Exception:  # noqa: BLE001 -- nothing to restore if it cannot be read
        previous = None
    try:
        yield
    finally:
        if previous is not None:
            try:
                app.DisplayFileAlerts = previous
            except Exception:  # noqa: BLE001
                pass


def prepare_output(file_path: str, overwrite: bool) -> None:
    """Refuse to replace an existing file unless asked to; create the folder."""
    if os.path.exists(file_path) and not overwrite:
        raise FileExistsError(
            f"'{file_path}' already exists. Nothing was written. Pass overwrite=true to "
            "replace it, or choose another file name."
        )
    output_dir = os.path.dirname(file_path)
    if output_dir and not os.path.exists(output_dir):
        os.makedirs(output_dir, exist_ok=True)


class CATIAConnection:
    """Manages connection to CATIA V5 via COM Automation."""

    # CATIA V5 COM ProgID
    CATIA_PROGID = "CATIA.Application"

    def __init__(self) -> None:
        self.app: Any | None = None
        self._initialized_com = False

    @property
    def is_connected(self) -> bool:
        """Check if we have an active CATIA connection."""
        if self.app is None:
            return False
        try:
            # Try accessing a property to verify the connection is alive
            _ = self.app.Caption
            return True
        except Exception:
            self.app = None
            return False

    def connect(self) -> str:
        """Connect to CATIA V5. Tries running instance first, then launches new one.

        Returns a status message string.
        """
        if not HAS_COM:
            raise RuntimeError(
                "pywin32 is not installed. Install it with: pip install pywin32\n"
                "Note: This MCP server requires Windows with CATIA V5 installed."
            )

        if self.is_connected:
            version = self._get_version()
            return f"Already connected to CATIA V5 ({version})"

        # Initialize COM for this thread
        if not self._initialized_com:
            pythoncom.CoInitialize()
            self._initialized_com = True

        # Phase 1: Try to attach to a running CATIA instance
        try:
            self.app = win32com.client.GetActiveObject(self.CATIA_PROGID)
            version = self._get_version()
            logger.info("Connected to running CATIA V5 instance (%s)", version)
            return f"Connected to running CATIA V5 instance ({version})"
        except Exception:
            logger.info("No running CATIA instance found, launching new one...")

        # Phase 2: Launch a new CATIA instance
        try:
            self.app = win32com.client.Dispatch(self.CATIA_PROGID)
            self.app.Visible = True
            version = self._get_version()
            logger.info("Launched new CATIA V5 instance (%s)", version)
            return f"Launched new CATIA V5 instance ({version})"
        except Exception as e:
            self.app = None
            raise RuntimeError(
                f"Failed to connect to CATIA V5: {e}\n"
                "Make sure CATIA V5 is installed and licensed on this machine."
            ) from e

    def disconnect(self) -> str:
        """Disconnect from CATIA V5 (does not close CATIA)."""
        if self.app is not None:
            self.app = None
        if self._initialized_com:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
            self._initialized_com = False
        return "Disconnected from CATIA V5"

    def ensure_connected(self) -> None:
        """Ensure we have an active CATIA connection, connecting if needed."""
        if not self.is_connected:
            self.connect()

    def _get_version(self) -> str:
        """Get CATIA version string."""
        try:
            # CATIA V5 exposes SystemService.Environ or Caption
            caption = self.app.Caption
            return caption if caption else "unknown version"
        except Exception:
            return "unknown version"

    # ── Helper properties for quick access to CATIA objects ──

    @property
    def documents(self) -> Any:
        """Get the CATIA Documents collection."""
        self.ensure_connected()
        return self.app.Documents

    @property
    def active_document(self) -> Any:
        """Get the active CATIA document."""
        self.ensure_connected()
        try:
            return self.app.ActiveDocument
        except Exception:
            raise RuntimeError("No active document in CATIA. Create or open a document first.")

    @property
    def active_window(self) -> Any:
        """Get the active window (CATIA V5 has no ActiveEditor)."""
        self.ensure_connected()
        return self.app.ActiveWindow

    @property
    def hso(self) -> Any:
        """Get the Highlighted Set of Objects (selection)."""
        self.ensure_connected()
        return self.active_document.Selection

    def refresh_display(self) -> None:
        """Refresh the CATIA 3D view."""
        try:
            self.active_window.ActiveViewer.Reframe()
        except Exception:
            pass

    # ── Document type detection ──

    def get_active_part(self) -> Any:
        """Get the Part object from the active PartDocument."""
        doc = self.active_document
        try:
            return doc.Part
        except Exception:
            raise RuntimeError(
                "Active document is not a Part document. "
                "Open or create a Part document first."
            )

    def get_active_product(self) -> Any:
        """Get the Product object from the active ProductDocument."""
        doc = self.active_document
        try:
            return doc.Product
        except Exception:
            raise RuntimeError(
                "Active document is not a Product document. "
                "Open or create an Assembly (Product) document first."
            )

    def get_active_part_body(self) -> Any:
        """Get the active Part Design Body from the active Part document.

        Returns the body that is currently 'in work': the InWorkObject itself
        when it is a Body, or the owning Body when the InWorkObject is a solid
        feature or Sketch inside a Body. Falls back to ``part.MainBody`` when
        the InWorkObject is a Geometrical Set (GSD) element or unset.
        """
        part = self.get_active_part()
        body = resolve_in_work_body(part)
        return body if body is not None else part.MainBody

    def get_body(self, body_name: str | None = None) -> Any:
        """The named Part Design body, or the active one when no name is given."""
        if not body_name:
            return self.get_active_part_body()
        bodies = self.get_active_part().Bodies
        for index in range(1, bodies.Count + 1):
            if str(bodies.Item(index).Name) == body_name:
                return bodies.Item(index)
        names = ", ".join(str(bodies.Item(i).Name) for i in range(1, bodies.Count + 1))
        raise RuntimeError(f"No body named '{body_name}'. Top-level bodies: {names or 'none'}.")

    def other_bodies_with_features(self, body: Any) -> list[str]:
        """'Name (n features)' for each OTHER body that has features, to point an empty-body
        message at where the solid is. Multi-body parts often keep the work outside the main body."""
        found = []
        try:
            bodies = self.get_active_part().Bodies
            for index in range(1, bodies.Count + 1):
                other = bodies.Item(index)
                if str(other.Name) != str(body.Name) and other.Shapes.Count:
                    found.append(f"{other.Name} ({other.Shapes.Count} features)")
        except Exception:  # noqa: BLE001 -- a hint only
            pass
        return found

    def empty_body_message(self, body: Any) -> str:
        """Why a body gave no topology, with where to look instead."""
        text = f"Body '{body.Name}' has no solid features"
        others = self.other_bodies_with_features(body)
        if others:
            text += f". Bodies that do: {', '.join(others)}. Pass body_name to use one of them"
        return text

    def get_origin_elements(self) -> dict[str, Any]:
        """Get the origin planes (XY, YZ, ZX) from the active Part."""
        part = self.get_active_part()
        origin = part.OriginElements
        return {
            "xy": origin.PlaneXY,
            "yz": origin.PlaneYZ,
            "zx": origin.PlaneZX,
        }
