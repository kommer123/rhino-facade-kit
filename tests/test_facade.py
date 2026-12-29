"""Host-independent smoke tests for the Rhino 7 facade exporter.

Run: python3 -B tests/test_facade.py -v
No real model is opened. CPython adapters exercise the exporter logic and actual
temporary ZIP contents. These cannot test RhinoCommon overload binding, Rhino's
UI, IronPython, .NET/Mono assembly availability, or a real CAD document.
"""

import itertools
import json
import os
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase, main, mock
import uuid
import zipfile

SCRIPT = Path(__file__).resolve().parents[1] / "Rhino7_Station_Facade.py"


# Minimal .NET stream and ZIP adapters. The exporter still owns all stream
# control, buffer iteration, ZIP member naming, final move and cleanup logic.
class Stream:
    def __init__(self, handle):
        self.file = handle

    def Read(self, buf, start, size):
        data = self.file.read(size)
        buf[start : start + len(data)] = data
        return len(data)

    def Write(self, buf, start, size):
        self.file.write(buf[start : start + size])

    def WriteLine(self, line):
        self.file.write(line + "\n")

    def Dispose(self):
        self.file.close()


class Archive:
    def __init__(self, stream, mode, leave_open):
        self.archive = zipfile.ZipFile(
            stream.file, mode, compression=zipfile.ZIP_DEFLATED
        )

    def CreateEntry(self, key, level):
        return NS(Open=lambda: Stream(self.archive.open(key, "w")))

    def GetEntry(self, key):
        return NS(Length=self.archive.getinfo(key).file_size)

    def Dispose(self):
        self.archive.close()


def position(*p):
    return NS(X=p[0], Y=p[1], Z=p[2])


class Matrix:
    IsValid = True

    def __init__(self, rows):
        self.rows = rows

    def __getitem__(self, ij):
        i, j = ij
        return self.rows[i][j]


class Point:
    def __init__(self, coords):
        self.Location = position(*coords)

    def GetBoundingBox(self, accurate):
        return NS(IsValid=True, Min=self.Location, Max=self.Location)


class LayerTable:
    def __init__(self):
        self.items = []

    def add(self, name, parent=None, visible=True, locked=False):
        row = NS(
            IsLocked=locked,
            IsVisible=visible,
            Id=uuid.uuid4(),
            ParentLayerId=None,
            FullPath=name,
            Index=len(self.items),
        )
        if parent is not None:
            ancestor = self.items[parent]
            row.ParentLayerId = ancestor.Id
            row.FullPath = ancestor.FullPath + "::" + name
        self.items.append(row)
        return row.Index

    def FindIndex(self, index):
        return self.items[index]

    def Find(self, ident, ignore_deleted):
        return next((row.Index for row in self.items if row.Id == ident), -1)

    def FindId(self, ident):
        return next((row for row in self.items if row.Id == ident), None)


def part(layer, p=(1, 2, 3), name="构件", **kwargs):
    attrs = NS(Space="model", LayerIndex=layer, Name=name, GroupCount=0)
    data = dict(
        IsInstanceDefinitionGeometry=False,
        ObjectType="Point",
        Attributes=attrs,
        Id=uuid.uuid4(),
        IsHidden=False,
        IsLocked=False,
        Geometry=Point(p),
    )
    return NS(**dict(data, **kwargs))


def stubs(directory, doc):
    dialogs = []
    io = NS(
        File=NS(
            WriteAllText=lambda p, s, enc: Path(p).write_text(s, encoding="utf8"),
            Create=lambda p: Stream(open(p, "xb")),
            OpenRead=lambda p: Stream(open(p, "rb")),
            Exists=os.path.isfile,
            Delete=os.remove,
            Move=os.rename,
        ),
        Directory=NS(
            Exists=os.path.isdir,
            CreateDirectory=os.mkdir,
            Delete=lambda path, recursive: os.rmdir(path),
        ),
        Path=NS(Combine=os.path.join),
        StreamWriter=lambda p, append, enc: Stream(
            open(p, "a" if append else "w", encoding="utf8")
        ),
        FileInfo=lambda p: NS(Length=os.path.getsize(p)),
        IOException=OSError,
    )
    system = NS(
        IO=io,
        Guid=NS(Empty=None, NewGuid=uuid.uuid4),
        Byte=int,
        OutOfMemoryException=MemoryError,
        Array=NS(
            CreateInstance=lambda kind, size: type(
                "Buffer", (bytearray,), {"Length": size}
            )(size)
        ),
    )
    geom = NS(
        Point=Point,
        **{
            k: type(k, (), {})
            for k in (
                "Brep",
                "Curve",
                "Extrusion",
                "Mesh",
                "Surface",
                "PointCloud",
                "PolylineCurve",
            )
        }
    )
    rhino = NS(
        Geometry=geom,
        RhinoApp=NS(Wait=lambda: None, WriteLine=lambda line: None),
        RhinoMath=NS(
            UnitScale=lambda unit, target: {
                "Meters": 1000,
                "Inches": 25.4,
                "Millimeters": 1,
            }[unit]
        ),
        UnitSystem=NS(Millimeters="Millimeters"),
        DocObjects=NS(ActiveSpace=NS(PageSpace="page"), ObjectEnumeratorSettings=NS),
    )
    context = NS(doc=doc, escape_test=lambda throw: False)
    rs = NS(
        ListBox=lambda items, *args: items[2] if "数据" in items[2] else items[0],
        BrowseForFolder=lambda *args: directory,
        RealBox=lambda *args: None,
        MessageBox=lambda message, *args: dialogs.append(message),
    )
    return {
        "System": system,
        "System.Text": NS(UTF8Encoding=lambda emit_bom: None),
        "System.IO": io,
        "System.IO.Compression": NS(
            ZipArchive=Archive,
            ZipArchiveMode=NS(Create="w", Read="r"),
            CompressionLevel=NS(Optimal=1),
        ),
        "clr": NS(AddReference=lambda name: None),
        "Rhino": rhino,
        "Rhino.Geometry": geom,
        "rhinoscriptsyntax": rs,
        "scriptcontext": context,
    }, dialogs


class ExportChecks(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.layers = LayerTable()
        self.items = []
        self.doc = NS(
            Layers=self.layers,
            ModelUnitSystem="Meters",
            ModelAbsoluteTolerance=0.001,
            RuntimeSerialNumber=12,
            Objects=NS(GetObjectList=lambda opts: self.items),
        )
        self.modules, self.dialogs = stubs(temp.name, self.doc)
        env = mock.patch.dict(sys.modules, self.modules)
        env.start()
        self.addCleanup(env.stop)
        self.f = NS(
            **runpy.run_path(
                str(SCRIPT), init_globals={"xrange": range, "unicode": str}
            )
        )

    def survey(self):
        survey = self.f.Survey(self.doc, 1000, "visible", True, lambda *_: None)
        manifest = survey.run(self.items, str(self.out), "Meters")
        records = [
            json.loads(line)
            for line in (self.out / "parts.jsonl")
            .read_text(encoding="utf8")
            .splitlines()
        ]
        return manifest, records

    def populate(self):
        for i, key in enumerate(self.f.TARGETS):
            self.items.append(part(self.layers.add(key), p=(i, 1, 2)))

    def test_affine_box_agrees_with_all_corners(self):
        matrix = Matrix([[0, -1, 0, 2], [-2, 0, 0.5, -3], [0, 0.3, 1, 0]])
        a = self.f.affine(matrix, 1000)
        self.assertEqual(a[0], [0, -1, 0, 2000])
        box = [[-4, 2, -2], [6, 8, 4]]
        corners = list(itertools.product(*zip(*box)))
        projected = [
            [r[3] + sum(x * y for x, y in zip(r, p)) for r in a] for p in corners
        ]
        expected = [[round(fn(col), 5) for col in zip(*projected)] for fn in (min, max)]
        self.assertEqual(self.f.transform_box(a, box), expected)
        self.assertEqual(self.f.transform_box(self.f.I, box), box)
        for x in (float("inf"), float("nan"), -1e200):
            with self.assertRaises(ValueError):
                self.f.fmt(x)

    def test_units_known_manual_and_cancel(self):
        rs = self.modules["rhinoscriptsyntax"]
        self.assertEqual(self.f.units(self.doc, rs), (1000.0, "Meters"))
        self.doc.ModelUnitSystem = "Inches"
        self.assertEqual(self.f.units(self.doc, rs), (25.4, "Inches"))
        self.doc.ModelUnitSystem = "CustomUnits"
        with self.assertRaises(self.f.Cancel):
            self.f.units(self.doc, rs)
        rs.RealBox = lambda *args: 4.5
        self.assertEqual(self.f.units(self.doc, rs)[0], 4.5)

    def test_sampling_endpoints_and_limits(self):
        self.assertEqual(list(self.f.samples(5, 8)), list(range(5)))
        for n in (0, 1, 2, 18, 384):
            seq = list(self.f.samples(1000, n))
            self.assertEqual(len(seq), n)
            self.assertEqual(seq, sorted(set(seq)))
            if n >= 2:
                self.assertEqual((seq[0], seq[-1]), (0, 999))

    def test_visibility_paper_space_and_inherited_lock(self):
        group = self.layers.add("父层 @keep", locked=True)
        child = self.layers.add("钣金", group)
        hidden = self.layers.add("隐藏", visible=False)
        other = self.layers.add("铝瓦", hidden)
        paper = part(child)
        paper.Attributes.Space = "page"
        self.items.extend(
            [
                part(child),
                part(child, name="@avoid"),
                part(other),
                paper,
                part(child, IsHidden=True),
                part(group),
                part(child, IsInstanceDefinitionGeometry=True),
            ]
        )
        info, rows = self.survey()
        self.assertEqual([r["tag"] for r in rows], ["keep", "avoid"])
        self.assertTrue(all(r["locked"] for r in rows))
        self.assertEqual(info["layer_totals_top_level"], {"钣金": 2})
        self.assertEqual(info["excluded_or_filtered"]["hidden"], 2)
        self.assertEqual(info["excluded_or_filtered"]["paper_space"], 1)
        self.assertTrue(info["recheck_recommended"])
        self.assertIn("铝瓦", info["missing_or_empty_layers"])

    def test_instance_reuse_and_millimetre_coordinates(self):
        target = self.layers.add("龙骨")
        child = self.layers.add("其他")
        leaf = part(child, p=(1, 2, 3), IsInstanceDefinitionGeometry=True)
        instance = NS(Index=7, Name="示例块", ObjectCount=1, Object=lambda i: leaf)
        for offset in (4, 10):
            shift = Matrix([[1, 0, 0, offset], [0, 1, 0, 0], [0, 0, 1, 0]])
            self.items.append(
                part(
                    target,
                    ObjectType="InstanceReference",
                    InstanceDefinition=instance,
                    InstanceXform=shift,
                )
            )
        info, rows = self.survey()
        self.assertEqual(info["record_count"], 3)
        self.assertEqual(info["definition_count"], 1)
        self.assertEqual(info["assembly_counts"]["placed_leaves"], 2)
        self.assertEqual(rows[0]["owner"], 7)
        self.assertEqual(rows[0]["P"], [1000, 2000, 3000])
        self.assertEqual(rows[1]["T"][0][3], 4000)
        self.assertEqual(
            info["bounds_world_estimate"], [[5000, 2000, 3000], [11000, 2000, 3000]]
        )

    def test_end_to_end_zip_and_cleanup(self):
        self.populate()
        self.f.main()
        artifacts = list(self.out.iterdir())
        self.assertEqual(len(artifacts), 1, self.dialogs)
        self.assertEqual(artifacts[0].suffix, ".zip", self.dialogs)
        with zipfile.ZipFile(artifacts[0]) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(set(z.namelist()), set(self.f.NAMES))
            info = json.loads(z.read("manifest.json"))
            self.assertEqual(info["coordinate_unit"], "mm")
            self.assertEqual(info["extent_estimate"], [3000, 0, 0])
            self.assertAlmostEqual(info["fitting_tolerance_mm"], 0.01)
            self.assertFalse(info["issues"])
            self.assertEqual(len(z.read("parts.jsonl").splitlines()), 4)
            self.assertEqual(len(json.loads(z.read("layers.json"))), 4)
            self.assertEqual(json.loads(z.read("blocks.json")), [])
            self.assertIn("龙骨", z.read("README.txt").decode("utf8"))

    def test_full_paths_do_not_merge_matching_leaf_names(self):
        a = self.layers.add("A")
        b = self.layers.add("B")
        first = self.layers.add("外壳", parent=a)
        second = self.layers.add("外壳", parent=b)
        self.items.extend([part(first), part(second)])
        survey = self.f.Survey(
            self.doc, 1000, "layers", True, lambda *_: None, ["A::外壳"]
        )
        info = survey.run(self.items, str(self.out), "Meters")
        self.assertEqual(info["layer_totals_top_level"], {"A::外壳": 1})
        self.assertEqual(info["missing_or_empty_layers"], [])

    def test_selected_uses_only_rhino_selection_and_skips_hidden(self):
        idx = self.layers.add("结构")
        self.doc.Objects.GetObjectList = lambda opts: (
            [part(idx), part(idx, IsHidden=True)] if opts.SelectedObjectsFilter else []
        )
        seq = self.f.top_objects(self.doc, "selected")
        survey = self.f.Survey(self.doc, 1, "selected", True, lambda *_: None, ())
        info = survey.run(seq, str(self.out), "Millimeters")
        self.assertEqual(info["record_count"], 1)
        self.assertEqual(info["layer_totals_top_level"], {"结构": 1})

    def test_cancel_scope_and_empty_preselection(self):
        rs = self.modules["rhinoscriptsyntax"]
        rs.ListBox = lambda *args: None
        self.f.main()
        self.assertFalse(list(self.out.iterdir()))
        rs.ListBox = lambda choices, *args: choices[2]
        rs.SelectedObjects = lambda: []
        self.f.main()
        self.assertIn("预选", self.dialogs[-1])
        self.assertFalse(list(self.out.iterdir()))

    def test_preview_sampling_and_escaped_layer_names(self):
        import xml.etree.ElementTree as ET

        idx = self.layers.add('门柱 & <柱> "A"')
        sample = self.f.Overview()
        for i in range(2500):
            sample.add({"box": [[i, 0, 0], [i + 1, 1, 2]], "layer": idx, "id": str(i)})
        self.assertLessEqual(len(sample.records), self.f.PREVIEW_LIMIT)
        self.assertEqual(sample.rows[idx]["box"], [[0, 0, 0], [2500, 1, 2]])
        bounds = sample.rows[idx]["box"]
        data = self.f.datums(bounds)
        self.assertEqual(
            (
                len(data["corners"]),
                len(data["centerlines"]),
                len(data["envelope_planes"]),
            ),
            (8, 3, 6),
        )
        layer = dict(
            sample.rows[idx], path=self.layers.items[idx].FullPath, color="FF0000"
        )
        svg = self.f.svg_overview(bounds, [layer], sample.records)
        self.assertIn("&lt;柱&gt;", svg)
        self.assertIn("门柱 &", "".join(ET.fromstring(svg).itertext()))

    def test_unavailable_3dm_writer_still_exports_datums(self):
        self.populate()
        self.modules["rhinoscriptsyntax"].ListBox = lambda choices, *args: choices[0]
        self.f.main()
        with zipfile.ZipFile(next(self.out.glob("*.zip"))) as z:
            manifest = json.loads(z.read("manifest.json"))
            self.assertFalse(manifest["preview"]["model"])
            self.assertTrue(manifest["recheck_recommended"])
            self.assertNotIn("skeleton.3dm", z.namelist())
            self.assertIn("overview.svg", z.namelist())
            self.assertEqual(
                json.loads(z.read("anchors.json"))["world"]["extent"], [3000, 0, 0]
            )

    def test_stream_more_than_one_buffer(self):
        blob = bytes(range(256)) * 2500
        (self.out / "big.bin").write_bytes(blob)
        ticks = []
        path = str(self.out / "chunked.zip")
        self.f.make_zip(
            str(self.out), path, ["big.bin"], lambda *args: ticks.append(args)
        )
        with zipfile.ZipFile(path) as z:
            self.assertEqual(z.read("big.bin"), blob)
        self.assertGreater(len(ticks), 1)

    def test_compression_failure_keeps_data_folder(self):
        self.populate()
        self.modules["clr"].AddReference = mock.Mock(
            side_effect=ImportError("mock compression missing")
        )
        self.f.main()
        folders = list(self.out.iterdir())
        self.assertEqual(len(folders), 1, self.dialogs)
        self.assertTrue(folders[0].is_dir())
        self.assertEqual({p.name for p in folders[0].iterdir()}, set(self.f.NAMES))
        self.assertTrue(self.dialogs)

    def test_esc_and_no_target_do_not_leave_partial_exports(self):
        self.items.append(part(self.layers.add("非目标")))
        self.f.main()
        self.assertEqual(list(self.out.iterdir()), [])
        self.populate()
        self.modules["scriptcontext"].escape_test = lambda throw: True
        self.f.main()
        self.assertEqual(list(self.out.iterdir()), [])


if __name__ == "__main__":
    main()
