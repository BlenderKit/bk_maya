"""Tests for the proxor mesh drawn by ``bk_maya.plugins.placement_locator``."""

from __future__ import annotations

import importlib
import os
import sys
import types
import unittest
from unittest import mock

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)


def _load_plugin():
    """Import the plug-in against a minimal stand-in for Maya's API."""
    om2 = types.SimpleNamespace(
        MTypeId=lambda value: value,
        MUserData=object,
        MFnPlugin=object,
        MPointArray=list,
        MColorArray=list,
        MPoint=lambda *xyz: xyz,
        MColor=lambda rgba: rgba,
    )
    omr2 = types.SimpleNamespace(MPxDrawOverride=object, MUIDrawManager=types.SimpleNamespace(kTriangles=0))
    api = types.SimpleNamespace(
        OpenMaya=om2, OpenMayaRender=omr2, OpenMayaUI=types.SimpleNamespace(MPxLocatorNode=object)
    )
    fakes = {
        "maya": types.SimpleNamespace(api=api),
        "maya.api": api,
        "maya.api.OpenMaya": api.OpenMaya,
        "maya.api.OpenMayaRender": api.OpenMayaRender,
        "maya.api.OpenMayaUI": api.OpenMayaUI,
    }
    name = "bk_maya.plugins.placement_locator"
    sys.modules.pop(name, None)
    with mock.patch.dict(sys.modules, fakes):
        module = importlib.import_module(name)
    sys.modules.pop(name, None)
    return module


class ProxorMeshDrawTest(unittest.TestCase):
    """The proxor is solid, darker at the bottom and cut off at the reveal height."""

    TRIANGLE = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 2.0, 0.0))

    @classmethod
    def setUpClass(cls):
        cls.plugin = _load_plugin()

    def _draw(self, progress, downloading):
        manager = mock.Mock()
        self.plugin._draw_proxor_mesh(
            manager, list(self.TRIANGLE), (0, 0, 0), 0.0, (0, 1, 0), 0.0, 2.0, progress, downloading
        )
        if not manager.mesh.called:
            return [], []
        _mode, points, _normals, colors = manager.mesh.call_args.args
        return points, colors

    def test_mesh_is_solid_and_darker_at_the_bottom(self):
        """Every vertex is opaque; only the brightness follows the height."""
        points, colors = self._draw(1.0, downloading=False)
        self.assertEqual(len(points), 3)
        self.assertEqual([c[3] for c in colors], [1.0, 1.0, 1.0])
        self.assertAlmostEqual(colors[0][1], 0.35)
        self.assertAlmostEqual(colors[2][1], 1.0)

    def test_download_cuts_the_mesh_at_the_reveal_height(self):
        """A half finished download shows the lower half, still opaque."""
        points, colors = self._draw(0.5, downloading=True)
        self.assertEqual(len(points), 6)
        self.assertAlmostEqual(max(p[1] for p in points), 1.0)
        self.assertEqual({c[3] for c in colors}, {1.0})

    def test_nothing_is_drawn_before_the_download_starts(self):
        """At 0 % no part of the mesh is revealed."""
        self.assertEqual(self._draw(0.0, downloading=True), ([], []))

    def test_finished_download_draws_the_whole_mesh(self):
        """At 100 % the mesh is not cut."""
        self.assertEqual(self._draw(1.0, downloading=True), self._draw(1.0, downloading=False))


if __name__ == "__main__":
    unittest.main()
