using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.Text;
using Rhino;
using Rhino.DocObjects;
using Rhino.Geometry;

namespace DrawingIntelligence.RhinoLink
{
    // One entry of a sync request, ready to send. The hash identifies its content.
    internal sealed class Payload
    {
        public string Hash;
        public string Json;
    }

    // FNV-1a, 64 bit: enough to tell whether an object changed since it was last sent.
    internal static class Fnv
    {
        public const ulong Start = 14695981039346656037UL;
        private const ulong Prime = 1099511628211UL;

        public static ulong Add(ulong hash, byte[] bytes)
        {
            unchecked
            {
                for (int index = 0; index < bytes.Length; index++) hash = (hash ^ bytes[index]) * Prime;
            }
            return hash;
        }

        public static ulong Add(ulong hash, string text)
        {
            unchecked
            {
                for (int index = 0; index < text.Length; index++) hash = (hash ^ text[index]) * Prime;
            }
            return hash;
        }

        public static string Text(ulong hash)
        {
            return hash.ToString("x16", CultureInfo.InvariantCulture);
        }
    }

    // ----------------------------------------------------------------------
    // Triangles, lines, and points gathered from Rhino geometry, in metres
    // ----------------------------------------------------------------------
    internal sealed class GeometryBuilder
    {
        public readonly List<float> Vertices = new List<float>();
        public readonly List<float> Normals = new List<float>();
        public readonly List<int> Triangles = new List<int>();
        public readonly List<int> Edges = new List<int>();
        public readonly List<ushort> Slots = new List<ushort>();
        public readonly List<float[]> Colors = new List<float[]>();
        // False once a mesh without vertex normals was added: the application then shades from the faces.
        public bool HasNormals = true;
        private readonly double _scale;

        public GeometryBuilder(double scale)
        {
            _scale = scale;
        }

        public int VertexCount
        {
            get { return Vertices.Count / 3; }
        }

        // The slot of a colour, shared by everything of that colour.
        public ushort Slot(float[] color)
        {
            for (int index = 0; index < Colors.Count; index++)
            {
                float[] known = Colors[index];
                if (known[0] == color[0] && known[1] == color[1] && known[2] == color[2] && known[3] == color[3])
                {
                    return (ushort)index;
                }
            }
            if (Colors.Count >= ushort.MaxValue) return (ushort)(Colors.Count - 1);
            Colors.Add(color);
            return (ushort)(Colors.Count - 1);
        }

        public void AddMesh(Mesh mesh, Transform placement, bool placed, ushort slot)
        {
            float[] vertices = mesh.Vertices.ToFloatArray();
            int count = vertices.Length / 3;
            if (count == 0) return;
            int offset = VertexCount;
            if (placed)
            {
                for (int index = 0; index < count; index++) Add(placement * mesh.Vertices.Point3dAt(index));
            }
            else if (_scale == 1.0)
            {
                Vertices.AddRange(vertices);
            }
            else
            {
                for (int index = 0; index < vertices.Length; index++) Vertices.Add((float)(vertices[index] * _scale));
            }

            if (HasNormals && mesh.Normals.Count == count)
            {
                float[] normals = mesh.Normals.ToFloatArray();
                if (placed)
                {
                    for (int index = 0; index < count; index++)
                    {
                        Vector3d normal = placement * new Vector3d(normals[index * 3], normals[index * 3 + 1], normals[index * 3 + 2]);
                        normal.Unitize();
                        Normals.Add((float)normal.X);
                        Normals.Add((float)normal.Y);
                        Normals.Add((float)normal.Z);
                    }
                }
                else
                {
                    Normals.AddRange(normals);
                }
            }
            else
            {
                HasNormals = false;
            }

            // Quads arrive as two triangles; a mirrored placement turns each triangle over.
            int[] faces = mesh.Faces.ToIntArray(true);
            bool mirrored = placed && placement.Determinant < 0.0;
            for (int index = 0; index + 2 < faces.Length; index += 3)
            {
                Triangles.Add(faces[index] + offset);
                Triangles.Add(faces[index + (mirrored ? 2 : 1)] + offset);
                Triangles.Add(faces[index + (mirrored ? 1 : 2)] + offset);
                Slots.Add(slot);
            }
        }

        public void AddPolyline(IList<Point3d> points, Transform placement, bool placed)
        {
            if (points.Count < 2) return;
            int offset = VertexCount;
            for (int index = 0; index < points.Count; index++)
            {
                AddPoint(points[index], placement, placed);
                if (index > 0)
                {
                    Edges.Add(offset + index - 1);
                    Edges.Add(offset + index);
                }
            }
        }

        public void AddPoint(Point3d point, Transform placement, bool placed)
        {
            Add(placed ? placement * point : point);
            // Lines and points have no normal; a zero keeps the list in step with the vertices.
            if (HasNormals)
            {
                Normals.Add(0f);
                Normals.Add(0f);
                Normals.Add(1f);
            }
        }

        private void Add(Point3d point)
        {
            Vertices.Add((float)(point.X * _scale));
            Vertices.Add((float)(point.Y * _scale));
            Vertices.Add((float)(point.Z * _scale));
        }
    }

    // ----------------------------------------------------------------------
    // Rhino objects as sync entries (see app/drawing_app/rhino/payload.py)
    // ----------------------------------------------------------------------
    internal sealed class Exporter
    {
        public const string DefinitionPrefix = "def:";
        // Largest angle between neighbouring segments of a curve's polyline, in radians.
        private const double AngleTolerance = 0.1;
        // A curve's polyline stays within this share of the curve's size.
        private const double ChordShare = 0.002;
        private const int MaxBlockDepth = 8;
        // Rhino shades objects whose display colour is black in a light grey.
        private static readonly Color DefaultSurface = Color.FromArgb(215, 215, 215);
        private readonly RhinoDoc _doc;
        private readonly double _scale;

        // `scale` is metres per model unit.
        public Exporter(RhinoDoc doc, double scale)
        {
            _doc = doc;
            _scale = scale;
        }

        public static string DefinitionKey(InstanceDefinition definition)
        {
            return DefinitionPrefix + definition.Id.ToString("D");
        }

        // Geometry the application can show; annotations, hatches, lights, and the like are left out.
        public static bool Supported(RhinoObject obj)
        {
            GeometryBase geometry = obj.Geometry;
            return geometry is Mesh || geometry is Brep || geometry is Extrusion || geometry is SubD ||
                geometry is Surface || geometry is Curve || geometry is Rhino.Geometry.Point ||
                geometry is PointCloud || obj is InstanceObject;
        }

        // Visible in Rhino: not hidden, and on a layer that is on.
        public bool Shown(RhinoObject obj)
        {
            if (obj.IsDeleted || !obj.Visible || obj.Attributes.Mode == ObjectMode.Hidden) return false;
            Layer layer = LayerOf(obj.Attributes);
            return layer == null || layer.IsVisible;
        }

        // The mesh of one object, keyed by its id; null when there is nothing to show.
        public Payload Geometry(RhinoObject obj)
        {
            GeometryBuilder builder = new GeometryBuilder(_scale);
            Append(builder, obj, Transform.Identity, false, 0);
            return builder.VertexCount == 0 ? null : Encode(obj.Id.ToString("D"), builder, false);
        }

        // The shared mesh of a block: its visible members, nested blocks included, each in its own colour.
        public Payload Definition(InstanceDefinition definition)
        {
            GeometryBuilder builder = new GeometryBuilder(_scale);
            AppendDefinition(builder, definition, Transform.Identity, false, 0);
            return Encode(DefinitionKey(definition), builder, true);
        }

        // Name, layer, colour, and placement of one object.
        public Payload Attributes(RhinoObject obj, string meshKey)
        {
            InstanceObject instance = obj as InstanceObject;
            string name = obj.Name;
            if (string.IsNullOrEmpty(name) && instance != null && instance.InstanceDefinition != null)
            {
                name = instance.InstanceDefinition.Name;
            }
            if (string.IsNullOrEmpty(name))
            {
                name = obj.ShortDescription(false) ?? "object";
                if (name.Length > 0) name = char.ToUpperInvariant(name[0]) + name.Substring(1);
            }
            Layer layer = LayerOf(obj.Attributes);
            StringBuilder body = new StringBuilder();
            body.Append("\"name\":");
            Json.Text(body, name);
            body.Append(",\"layer\":");
            Json.Text(body, layer != null ? layer.FullPath : "");
            body.Append(",\"mesh\":");
            Json.Text(body, meshKey);
            if (instance != null)
            {
                Transform placement = instance.InstanceXform;
                body.Append(",\"matrix\":[");
                for (int row = 0; row < 4; row++)
                {
                    for (int column = 0; column < 4; column++)
                    {
                        if (row + column > 0) body.Append(',');
                        double value = placement[row, column];
                        // The translation is a length; the rest of the matrix has no unit.
                        if (column == 3 && row < 3) value *= _scale;
                        body.Append(Json.Number(value));
                    }
                }
                body.Append(']');
            }
            else
            {
                body.Append(",\"colors\":[");
                AppendColor(body, ColorOf(obj, !(obj.Geometry is Curve)));
                body.Append(']');
            }
            Payload payload = new Payload();
            payload.Hash = Fnv.Text(Fnv.Add(Fnv.Start, body.ToString()));
            StringBuilder json = new StringBuilder(body.Length + 96);
            json.Append("{\"id\":");
            Json.Text(json, obj.Id.ToString("D"));
            json.Append(",\"hash\":\"").Append(payload.Hash).Append("\",").Append(body).Append('}');
            payload.Json = json.ToString();
            return payload;
        }

        // --- 1) GATHERING GEOMETRY ---
        private void AppendDefinition(GeometryBuilder builder, InstanceDefinition definition, Transform placement,
            bool placed, int depth)
        {
            if (definition == null || definition.IsDeleted || depth > MaxBlockDepth) return;
            foreach (RhinoObject member in definition.GetObjects())
            {
                if (member == null || !MemberShown(member)) continue;
                InstanceObject nested = member as InstanceObject;
                if (nested != null)
                {
                    AppendDefinition(builder, nested.InstanceDefinition, placement * nested.InstanceXform, true, depth + 1);
                    continue;
                }
                if (!Supported(member)) continue;
                Append(builder, member, placement, placed, builder.Slot(ColorOf(member, true)));
            }
        }

        private bool MemberShown(RhinoObject member)
        {
            if (member.Attributes.Mode == ObjectMode.Hidden) return false;
            Layer layer = LayerOf(member.Attributes);
            return layer == null || layer.IsVisible;
        }

        private void Append(GeometryBuilder builder, RhinoObject obj, Transform placement, bool placed, ushort slot)
        {
            GeometryBase geometry = obj.Geometry;
            Curve curve = geometry as Curve;
            Rhino.Geometry.Point point = geometry as Rhino.Geometry.Point;
            PointCloud cloud = geometry as PointCloud;
            if (curve != null)
            {
                AppendCurve(builder, curve, placement, placed);
            }
            else if (point != null)
            {
                builder.AddPoint(point.Location, placement, placed);
            }
            else if (cloud != null)
            {
                foreach (Point3d location in cloud.GetPoints()) builder.AddPoint(location, placement, placed);
            }
            else
            {
                foreach (Mesh mesh in RenderMeshes(obj))
                {
                    if (mesh != null) builder.AddMesh(mesh, placement, placed, slot);
                }
                // The edges of surfaces and polysurfaces are drawn as lines, as Rhino draws them.
                Curve[] wires = null;
                Brep brep = geometry as Brep;
                Extrusion extrusion = geometry as Extrusion;
                if (brep != null) wires = brep.GetWireframe(-1);
                else if (extrusion != null) wires = extrusion.GetWireframe();
                if (wires != null)
                {
                    foreach (Curve wire in wires)
                    {
                        if (wire != null) AppendCurve(builder, wire, placement, placed);
                    }
                }
            }
        }

        private void AppendCurve(GeometryBuilder builder, Curve curve, Transform placement, bool placed)
        {
            Polyline polyline;
            if (!curve.TryGetPolyline(out polyline))
            {
                double size = curve.GetBoundingBox(false).Diagonal.Length;
                double tolerance = Math.Max(_doc.ModelAbsoluteTolerance, size * ChordShare);
                PolylineCurve approximation = curve.ToPolyline(tolerance, AngleTolerance, 0.0, 0.0);
                if (approximation == null || !approximation.TryGetPolyline(out polyline)) return;
            }
            builder.AddPolyline(polyline, placement, placed);
        }

        // The meshes Rhino shades the object with, made now if the object has not been shaded yet.
        private static Mesh[] RenderMeshes(RhinoObject obj)
        {
            GeometryBase geometry = obj.Geometry;
            Mesh own = geometry as Mesh;
            if (own != null) return new[] { own };
            Mesh[] meshes = obj.GetMeshes(MeshType.Render);
            if (meshes == null || meshes.Length == 0)
            {
                obj.CreateMeshes(MeshType.Render, obj.GetRenderMeshParameters(), false);
                meshes = obj.GetMeshes(MeshType.Render);
            }
            if (meshes != null && meshes.Length > 0) return meshes;
            // Objects Rhino keeps no render mesh for.
            Brep brep = geometry as Brep;
            Extrusion extrusion = geometry as Extrusion;
            Surface surface = geometry as Surface;
            SubD subd = geometry as SubD;
            if (extrusion != null) brep = extrusion.ToBrep(false);
            else if (surface != null) brep = surface.ToBrep();
            if (brep != null) meshes = Mesh.CreateFromBrep(brep, MeshingParameters.FastRenderMesh);
            else if (subd != null)
            {
                Mesh limit = Mesh.CreateFromSubD(subd, 3);
                if (limit != null) meshes = new[] { limit };
            }
            return meshes ?? new Mesh[0];
        }

        // --- 2) ATTRIBUTES ---
        private Layer LayerOf(ObjectAttributes attributes)
        {
            int index = attributes.LayerIndex;
            return index >= 0 && index < _doc.Layers.Count ? _doc.Layers[index] : null;
        }

        // sRGB red, green, blue and alpha, each 0 to 1: the render material's colour where one is assigned,
        // otherwise the display colour.
        private float[] ColorOf(RhinoObject obj, bool surface)
        {
            ObjectAttributes attributes = obj.Attributes;
            int material = -1;
            if (attributes.MaterialSource == ObjectMaterialSource.MaterialFromObject)
            {
                material = attributes.MaterialIndex;
            }
            else if (attributes.MaterialSource == ObjectMaterialSource.MaterialFromLayer)
            {
                Layer layer = LayerOf(attributes);
                if (layer != null) material = layer.RenderMaterialIndex;
            }
            Color color;
            double alpha = 1.0;
            if (surface && material >= 0 && material < _doc.Materials.Count)
            {
                Material assigned = _doc.Materials[material];
                color = assigned.DiffuseColor;
                alpha = Math.Max(0.0, Math.Min(1.0, 1.0 - assigned.Transparency));
            }
            else
            {
                color = attributes.DrawColor(_doc);
                if (surface && color.R == 0 && color.G == 0 && color.B == 0) color = DefaultSurface;
            }
            return new[] { color.R / 255f, color.G / 255f, color.B / 255f, (float)alpha };
        }

        private static void AppendColor(StringBuilder output, float[] color)
        {
            output.Append('[');
            for (int index = 0; index < 4; index++)
            {
                if (index > 0) output.Append(',');
                output.Append(color[index].ToString("0.####", CultureInfo.InvariantCulture));
            }
            output.Append(']');
        }

        // --- 3) ENCODING ---
        private static Payload Encode(string key, GeometryBuilder builder, bool ownColors)
        {
            byte[] vertices = Bytes(builder.Vertices.ToArray(), sizeof(float));
            byte[] normals = builder.HasNormals && builder.Triangles.Count > 0
                ? Bytes(builder.Normals.ToArray(), sizeof(float)) : new byte[0];
            byte[] triangles = Bytes(builder.Triangles.ToArray(), sizeof(int));
            byte[] edges = Bytes(builder.Edges.ToArray(), sizeof(int));
            byte[] slots = ownColors && builder.Colors.Count > 1
                ? Bytes(builder.Slots.ToArray(), sizeof(ushort)) : new byte[0];
            StringBuilder colors = new StringBuilder();
            if (ownColors)
            {
                foreach (float[] color in builder.Colors)
                {
                    if (colors.Length > 0) colors.Append(',');
                    AppendColor(colors, color);
                }
            }
            ulong hash = Fnv.Start;
            foreach (byte[] part in new[] { vertices, normals, triangles, edges, slots })
            {
                // The length keeps parts apart: the same bytes split differently are another mesh.
                hash = Fnv.Add(Fnv.Add(hash, part.Length.ToString(CultureInfo.InvariantCulture)), part);
            }
            hash = Fnv.Add(hash, colors.ToString());

            Payload payload = new Payload();
            payload.Hash = Fnv.Text(hash);
            StringBuilder json = new StringBuilder((vertices.Length + normals.Length + triangles.Length + edges.Length) * 4 / 3 + 256);
            json.Append("{\"key\":");
            Json.Text(json, key);
            json.Append(",\"hash\":\"").Append(payload.Hash).Append('"');
            Part(json, "v", vertices);
            Part(json, "n", normals);
            Part(json, "f", triangles);
            Part(json, "e", edges);
            Part(json, "slots", slots);
            if (ownColors) json.Append(",\"colors\":[").Append(colors).Append(']');
            json.Append('}');
            payload.Json = json.ToString();
            return payload;
        }

        private static void Part(StringBuilder json, string name, byte[] bytes)
        {
            if (bytes.Length == 0) return;
            json.Append(",\"").Append(name).Append("\":\"").Append(Convert.ToBase64String(bytes)).Append('"');
        }

        // Little-endian values, as every Windows machine Rhino runs on stores them.
        private static byte[] Bytes(Array values, int size)
        {
            byte[] bytes = new byte[values.Length * size];
            Buffer.BlockCopy(values, 0, bytes, 0, bytes.Length);
            return bytes;
        }
    }
}
