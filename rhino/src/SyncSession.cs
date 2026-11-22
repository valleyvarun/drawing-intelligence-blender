using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using Rhino;
using Rhino.DocObjects;
using Rhino.DocObjects.Tables;

namespace DrawingIntelligence.RhinoLink
{
    internal enum SyncState
    {
        Stopped,
        Starting,
        Syncing
    }

    // ----------------------------------------------------------------------
    // Live sync from the Rhino document to Drawing Intelligence.
    //
    // Nothing runs while the document is unchanged. Rhino's events mark the objects that changed; a timer,
    // started by the first mark and stopped when everything is sent, exports them in short slices so Rhino
    // stays responsive. A background thread sends the requests, and another keeps one request open that the
    // application answers when it needs something sent again (after an undo there, or another drawing).
    // The receiving side is app/drawing_app/rhino.
    // ----------------------------------------------------------------------
    internal sealed class SyncSession
    {
        public static readonly SyncSession Instance = new SyncSession();

        private const double TickSeconds = 0.05;
        // Export work per tick, and the quiet time after a change before it is sent.
        private const int TickBudgetMilliseconds = 30;
        private const int DebounceMilliseconds = 150;
        // One request stays small enough for the application to apply between two frames.
        private const int BatchCharacters = 2 * 1024 * 1024;
        // Exporting pauses while this much is waiting to be sent: the application is busy.
        private const long PendingLimit = 6L * 1024 * 1024;
        private const int BridgeWaitSeconds = 30;
        private const int LaunchTimeoutSeconds = 180;
        private const string RootSetting = "AppRoot";

        // One request: a batch of changes, or the first or last of a full sync.
        private sealed class Outgoing
        {
            public string Json;
            public bool Begin;
        }

        // One pass over changed objects (or all of them), spread over as many ticks as it needs.
        private sealed class Pass
        {
            public readonly Queue<KeyValuePair<Guid, bool>> Ids = new Queue<KeyValuePair<Guid, bool>>();
            public readonly HashSet<string> ExportedDefinitions = new HashSet<string>();
            public bool Full;
            public bool Definitions;
            public bool Commit;
            public bool Started;
            public bool Sent;
        }

        private sealed class Batch
        {
            public readonly List<string> Meshes = new List<string>();
            public readonly List<string> Objects = new List<string>();
            public readonly List<string> Remove = new List<string>();
            public readonly List<string> RemoveMeshes = new List<string>();
            public int Characters;
            public bool Begin;
            public bool End;
            public bool Commit;

            public bool HasContent
            {
                get { return Meshes.Count + Objects.Count + Remove.Count + RemoveMeshes.Count > 0; }
            }
        }

        public SyncState State { get; private set; }
        public string Status { get; private set; }
        public event EventHandler Changed;

        // Raised by every start and stop: callbacks from an earlier run are ignored.
        private volatile int _run;
        private string _session;
        private BlockingCollection<Outgoing> _outbox;
        private long _pendingCharacters;
        private Eto.Forms.UITimer _timer;
        private bool _hooked;

        // What the application has: object id and mesh key to the hash last sent, and each object's mesh.
        private readonly Dictionary<Guid, string> _sentObjects = new Dictionary<Guid, string>();
        private readonly Dictionary<string, string> _sentMeshes = new Dictionary<string, string>();
        private readonly Dictionary<Guid, string> _objectMesh = new Dictionary<Guid, string>();
        private int _appObjects;

        // What changed since: object id to whether its geometry must be exported again.
        private readonly Dictionary<Guid, bool> _dirty = new Dictionary<Guid, bool>();
        private readonly Stopwatch _sinceChange = new Stopwatch();
        private bool _definitionsDirty;
        private bool _fullRequested;
        private bool _commitPending;
        private Pass _pass;
        private uint _documentSerial;
        private double _scale;
        private bool _opening;
        private DateTime _openingSince;

        private SyncSession()
        {
            Status = "";
        }

        // ----------------------------------------------------------------------
        // Play and stop
        // ----------------------------------------------------------------------
        public void Toggle()
        {
            if (State == SyncState.Stopped) Start();
            else Stop("");
        }

        public void Start()
        {
            if (State != SyncState.Stopped) return;
            int run = ++_run;
            SetState(SyncState.Starting, "Looking for " + AppLocator.AppName + "...");
            string remembered = Setting();
            string folder = Path.GetDirectoryName(typeof(SyncSession).Assembly.Location) ?? "";
            Thread thread = new Thread(delegate() { Connect(run, remembered, folder); });
            thread.IsBackground = true;
            thread.Name = "Drawing Intelligence connect";
            thread.Start();
        }

        // Stops syncing; what was synced stays in the application. `reason` is shown under the button.
        public void Stop(string reason)
        {
            SyncState previous = State;
            _run++;
            Unhook();
            if (_timer != null) _timer.Stop();
            BlockingCollection<Outgoing> outbox = _outbox;
            _outbox = null;
            if (outbox != null)
            {
                try
                {
                    if (previous == SyncState.Syncing)
                    {
                        Outgoing close = new Outgoing();
                        close.Json = "{\"session\":" + Json.Text(_session) + ",\"close\":true}";
                        outbox.Add(close);
                    }
                    // The sender finishes what is queued, then closes its connection.
                    outbox.CompleteAdding();
                }
                catch (InvalidOperationException)
                {
                }
            }
            _pass = null;
            _dirty.Clear();
            SetState(SyncState.Stopped, reason ?? "");
        }

        private void SetState(SyncState state, string status)
        {
            State = state;
            Status = status;
            EventHandler changed = Changed;
            if (changed != null) changed(this, EventArgs.Empty);
        }

        private void SetStatus(string status)
        {
            if (Status == status) return;
            SetState(State, status);
        }

        private void Post(int run, Action action)
        {
            RhinoApp.InvokeOnUiThread(new Action(delegate()
            {
                if (run == _run) action();
            }));
        }

        private static string Setting()
        {
            DrawingIntelligencePlugIn plugin = DrawingIntelligencePlugIn.Instance;
            return plugin == null ? "" : plugin.Settings.GetString(RootSetting, "");
        }

        private static void Remember(string root)
        {
            DrawingIntelligencePlugIn plugin = DrawingIntelligencePlugIn.Instance;
            if (plugin != null && !string.Equals(Setting(), root, StringComparison.OrdinalIgnoreCase))
            {
                plugin.Settings.SetString(RootSetting, root);
                plugin.SaveSettings();
            }
        }

        // ----------------------------------------------------------------------
        // Connecting: use the running application, or start it and wait for it
        // ----------------------------------------------------------------------
        private void Connect(int run, string remembered, string pluginFolder)
        {
            try
            {
                bool launched = false;
                Stopwatch waited = Stopwatch.StartNew();
                while (run == _run)
                {
                    List<string> roots = AppLocator.Roots(remembered, pluginFolder);
                    BridgeAddress address = AppLocator.Running(roots);
                    BridgeClient commands = address != null ? Open(address) : null;
                    BridgeClient watch = commands != null ? Open(address) : null;
                    if (watch != null)
                    {
                        if (run != _run)
                        {
                            commands.Dispose();
                            watch.Dispose();
                            return;
                        }
                        Post(run, delegate() { Connected(run, address, commands, watch); });
                        return;
                    }
                    if (commands != null) commands.Dispose();
                    if (!launched)
                    {
                        if (roots.Count == 0)
                        {
                            Post(run, Locate);
                            return;
                        }
                        // A copy that is still opening has no bridge yet: give it time before starting another.
                        bool opening = false;
                        foreach (Process process in Process.GetProcessesByName(AppLocator.AppName))
                        {
                            opening = true;
                            process.Dispose();
                        }
                        if (!opening || waited.Elapsed.TotalSeconds > BridgeWaitSeconds)
                        {
                            AppLocator.Launch(roots[0]);
                            launched = true;
                            waited.Restart();
                        }
                        Post(run, delegate() { SetStatus("Starting " + AppLocator.AppName + "..."); });
                    }
                    else if (waited.Elapsed.TotalSeconds > LaunchTimeoutSeconds)
                    {
                        Post(run, delegate() { Stop(AppLocator.AppName + " did not open. Start it, then press play again."); });
                        return;
                    }
                    Thread.Sleep(500);
                }
            }
            catch (Exception error)
            {
                if (!(error is Win32Exception || error is IOException || error is UnauthorizedAccessException ||
                    error is InvalidOperationException))
                {
                    throw;
                }
                string message = error.Message;
                Post(run, delegate() { Stop(AppLocator.AppName + " could not be started: " + message); });
            }
        }

        // A connection the application answers on, or null: the discovery file can be left over from a crash.
        private static BridgeClient Open(BridgeAddress address)
        {
            BridgeClient client = null;
            try
            {
                client = new BridgeClient(address);
                client.ReplyTimeout = 5000;
                client.Request("ping", "{}");
                client.ReplyTimeout = 0;
                return client;
            }
            catch (Exception error)
            {
                if (!(error is SocketException || error is IOException || error is BridgeException)) throw;
                if (client != null) client.Dispose();
                return null;
            }
        }

        // No installation was found: ask once where the application is, and remember it.
        private void Locate()
        {
            Rhino.UI.OpenFileDialog dialog = new Rhino.UI.OpenFileDialog();
            dialog.Title = "Locate " + AppLocator.Executable;
            dialog.Filter = AppLocator.AppName + "|" + AppLocator.Executable;
            string root = dialog.ShowOpenDialog() && !string.IsNullOrEmpty(dialog.FileName)
                ? AppLocator.RootOf(dialog.FileName) : null;
            if (root == null)
            {
                Stop(AppLocator.AppName + " was not found. Install it, then press play again.");
                return;
            }
            Remember(root);
            Stop("");
            Start();
        }

        private void Connected(int run, BridgeAddress address, BridgeClient commands, BridgeClient watch)
        {
            Remember(address.Root);
            _session = Guid.NewGuid().ToString("N");
            _outbox = new BlockingCollection<Outgoing>();
            Interlocked.Exchange(ref _pendingCharacters, 0);
            _sentObjects.Clear();
            _sentMeshes.Clear();
            _objectMesh.Clear();
            _dirty.Clear();
            _appObjects = 0;
            _pass = null;
            _definitionsDirty = false;
            _commitPending = false;
            _fullRequested = true;
            _documentSerial = 0;
            _opening = false;

            BlockingCollection<Outgoing> outbox = _outbox;
            string session = _session;
            Thread sender = new Thread(delegate() { Send(run, commands, watch, outbox, session); });
            sender.IsBackground = true;
            sender.Name = "Drawing Intelligence sync";
            sender.Start();

            Hook();
            SetState(SyncState.Syncing, "Syncing...");
            Wake();
        }

        // ----------------------------------------------------------------------
        // Background threads
        // ----------------------------------------------------------------------
        private void Send(int run, BridgeClient commands, BridgeClient watch, BlockingCollection<Outgoing> outbox, string session)
        {
            bool watching = false;
            try
            {
                foreach (Outgoing item in outbox.GetConsumingEnumerable())
                {
                    Dictionary<string, object> reply = commands.Request("rhino_sync", item.Json);
                    Interlocked.Add(ref _pendingCharacters, -item.Json.Length);
                    if (item.Begin && !watching)
                    {
                        // The application knows the session now, so it can be asked what it needs.
                        watching = true;
                        Thread watcher = new Thread(delegate() { Watch(run, watch, session); });
                        watcher.IsBackground = true;
                        watcher.Name = "Drawing Intelligence watch";
                        watcher.Start();
                    }
                    Post(run, delegate() { Replied(reply); });
                }
            }
            catch (Exception error)
            {
                if (!(error is IOException || error is SocketException || error is ObjectDisposedException ||
                    error is BridgeException))
                {
                    throw;
                }
                string reason = error is BridgeException
                    ? "The sync stopped: " + error.Message
                    : AppLocator.AppName + " was closed.";
                Post(run, delegate() { Stop(reason); });
            }
            finally
            {
                commands.Dispose();
                if (!watching) watch.Dispose();
            }
        }

        // Keeps one request open; the application answers it when something must be sent again.
        private void Watch(int run, BridgeClient watch, string session)
        {
            string parameters = "{\"session\":" + Json.Text(session) + "}";
            try
            {
                while (run == _run)
                {
                    Dictionary<string, object> reply;
                    try
                    {
                        reply = watch.Request("rhino_wait", parameters);
                    }
                    catch (BridgeException)
                    {
                        // The application gave up on a long wait, or is closing: ask again.
                        Thread.Sleep(500);
                        continue;
                    }
                    if (true.Equals(Json.Get(reply, "stop")))
                    {
                        Post(run, delegate() { Stop("Another Rhino took over the sync."); });
                        return;
                    }
                    if (true.Equals(Json.Get(reply, "reset")))
                    {
                        Post(run, delegate()
                        {
                            _fullRequested = true;
                            Wake();
                        });
                    }
                    Dictionary<string, object> resend = Json.Get(reply, "resend") as Dictionary<string, object>;
                    if (resend != null)
                    {
                        List<string> objects = Json.Texts(Json.Get(resend, "objects"));
                        List<string> meshes = Json.Texts(Json.Get(resend, "meshes"));
                        Post(run, delegate() { Resend(objects, meshes); });
                    }
                }
            }
            catch (Exception error)
            {
                if (!(error is IOException || error is SocketException || error is ObjectDisposedException)) throw;
                Post(run, delegate() { Stop(AppLocator.AppName + " was closed."); });
            }
            finally
            {
                watch.Dispose();
            }
        }

        private void Replied(Dictionary<string, object> reply)
        {
            if (true.Equals(Json.Get(reply, "stop")))
            {
                Stop("Another Rhino took over the sync.");
                return;
            }
            object count = Json.Get(reply, "objects");
            if (count is double) _appObjects = (int)(double)count;
            ShowProgress();
        }

        // The application lost these (an undo there, or a deletion): send them again, whatever was sent before.
        private void Resend(List<string> objects, List<string> meshes)
        {
            bool commit = _commitPending;
            foreach (string text in objects)
            {
                Guid id;
                if (!Guid.TryParse(text, out id)) continue;
                if (_sentObjects.ContainsKey(id)) _sentObjects[id] = "";
                Mark(id, false);
            }
            foreach (string key in meshes)
            {
                if (_sentMeshes.ContainsKey(key)) _sentMeshes[key] = "";
                Guid id;
                if (Guid.TryParse(key, out id)) Mark(id, true);
                else _definitionsDirty = true;
            }
            // Putting back what the application lost is not a change of its own to undo there.
            _commitPending = commit;
            Wake();
        }

        // ----------------------------------------------------------------------
        // Rhino events: remember what changed, nothing more
        // ----------------------------------------------------------------------
        private void Hook()
        {
            if (_hooked) return;
            _hooked = true;
            RhinoDoc.AddRhinoObject += OnObjectAdded;
            RhinoDoc.UndeleteRhinoObject += OnObjectAdded;
            RhinoDoc.DeleteRhinoObject += OnObjectDeleted;
            RhinoDoc.ReplaceRhinoObject += OnObjectReplaced;
            RhinoDoc.ModifyObjectAttributes += OnAttributesModified;
            RhinoDoc.LayerTableEvent += OnLayerTable;
            RhinoDoc.MaterialTableEvent += OnMaterialTable;
            RhinoDoc.InstanceDefinitionTableEvent += OnDefinitionTable;
            RhinoDoc.DocumentPropertiesChanged += OnDocumentChanged;
            RhinoDoc.NewDocument += OnDocumentChanged;
            RhinoDoc.ActiveDocumentChanged += OnDocumentChanged;
            RhinoDoc.BeginOpenDocument += OnBeginOpen;
            RhinoDoc.EndOpenDocument += OnEndOpen;
            RhinoApp.Closing += OnClosing;
        }

        private void Unhook()
        {
            if (!_hooked) return;
            _hooked = false;
            RhinoDoc.AddRhinoObject -= OnObjectAdded;
            RhinoDoc.UndeleteRhinoObject -= OnObjectAdded;
            RhinoDoc.DeleteRhinoObject -= OnObjectDeleted;
            RhinoDoc.ReplaceRhinoObject -= OnObjectReplaced;
            RhinoDoc.ModifyObjectAttributes -= OnAttributesModified;
            RhinoDoc.LayerTableEvent -= OnLayerTable;
            RhinoDoc.MaterialTableEvent -= OnMaterialTable;
            RhinoDoc.InstanceDefinitionTableEvent -= OnDefinitionTable;
            RhinoDoc.DocumentPropertiesChanged -= OnDocumentChanged;
            RhinoDoc.NewDocument -= OnDocumentChanged;
            RhinoDoc.ActiveDocumentChanged -= OnDocumentChanged;
            RhinoDoc.BeginOpenDocument -= OnBeginOpen;
            RhinoDoc.EndOpenDocument -= OnEndOpen;
            RhinoApp.Closing -= OnClosing;
        }

        private void Mark(Guid id, bool geometry)
        {
            bool known;
            _dirty[id] = (_dirty.TryGetValue(id, out known) && known) || geometry;
            _commitPending = true;
            Wake();
        }

        // Starts the timer; it stops itself once nothing is left to send.
        private void Wake()
        {
            _sinceChange.Restart();
            if (State != SyncState.Syncing) return;
            if (_timer == null)
            {
                _timer = new Eto.Forms.UITimer();
                _timer.Interval = TickSeconds;
                _timer.Elapsed += Tick;
            }
            if (!_timer.Started) _timer.Start();
        }

        private void OnObjectAdded(object sender, RhinoObjectEventArgs e)
        {
            Mark(e.ObjectId, true);
        }

        private void OnObjectDeleted(object sender, RhinoObjectEventArgs e)
        {
            Mark(e.ObjectId, false);
        }

        private void OnObjectReplaced(object sender, RhinoReplaceObjectEventArgs e)
        {
            Mark(e.ObjectId, true);
        }

        private void OnAttributesModified(object sender, RhinoModifyObjectAttributesEventArgs e)
        {
            if (e.RhinoObject == null) return;
            if (e.RhinoObject.IsInstanceDefinitionGeometry) _definitionsDirty = true;
            Mark(e.RhinoObject.Id, false);
        }

        // A layer's colour, visibility, name, or material reaches every object on it and below it.
        private void OnLayerTable(object sender, LayerTableEventArgs e)
        {
            if (e.EventType == LayerTableEventType.Added || e.EventType == LayerTableEventType.Sorted ||
                e.EventType == LayerTableEventType.Current)
            {
                return;
            }
            RhinoDoc doc = e.Document;
            if (doc == null) return;
            Layer before = e.OldState;
            Layer after = e.NewState;
            if (e.EventType == LayerTableEventType.Modified && before != null && after != null &&
                before.Color == after.Color && before.IsVisible == after.IsVisible && before.Name == after.Name &&
                before.ParentLayerId == after.ParentLayerId && before.RenderMaterialIndex == after.RenderMaterialIndex)
            {
                // Locking, line types, and print settings are not shown in the application.
                return;
            }
            HashSet<int> layers = new HashSet<int>();
            layers.Add(e.LayerIndex);
            foreach (Layer layer in doc.Layers)
            {
                if (layer != null && layer.IsChildOf(e.LayerIndex)) layers.Add(layer.Index);
            }
            foreach (RhinoObject obj in doc.Objects.GetObjectList(Everything()))
            {
                if (layers.Contains(obj.Attributes.LayerIndex)) Mark(obj.Id, false);
            }
            // Block members take their colour and visibility from their layers too.
            if (doc.InstanceDefinitions.ActiveCount > 0) _definitionsDirty = true;
            _commitPending = true;
            Wake();
        }

        private void OnMaterialTable(object sender, MaterialTableEventArgs e)
        {
            foreach (Guid id in new List<Guid>(_sentObjects.Keys)) Mark(id, false);
            if (e.Document != null && e.Document.InstanceDefinitions.ActiveCount > 0) _definitionsDirty = true;
        }

        private void OnDefinitionTable(object sender, InstanceDefinitionTableEventArgs e)
        {
            _definitionsDirty = true;
            _commitPending = true;
            Wake();
        }

        // Another document, or other units: the next tick compares both and starts a full sync if needed.
        private void OnDocumentChanged(object sender, DocumentEventArgs e)
        {
            Wake();
        }

        private void OnBeginOpen(object sender, DocumentOpenEventArgs e)
        {
            // Objects arrive one by one while a file is read; they are sent once it is complete.
            _opening = true;
            _openingSince = DateTime.UtcNow;
        }

        private void OnEndOpen(object sender, DocumentOpenEventArgs e)
        {
            _opening = false;
            Wake();
        }

        private void OnClosing(object sender, EventArgs e)
        {
            Stop("");
        }

        private static ObjectEnumeratorSettings Everything()
        {
            ObjectEnumeratorSettings settings = new ObjectEnumeratorSettings();
            settings.NormalObjects = true;
            settings.LockedObjects = true;
            settings.HiddenObjects = true;
            settings.ActiveObjects = true;
            settings.ReferenceObjects = true;
            settings.IncludeLights = false;
            settings.IncludeGrips = false;
            settings.IncludePhantoms = false;
            settings.DeletedObjects = false;
            return settings;
        }

        // ----------------------------------------------------------------------
        // The timer: export what changed, a slice at a time
        // ----------------------------------------------------------------------
        private void Tick(object sender, EventArgs e)
        {
            if (State != SyncState.Syncing)
            {
                _timer.Stop();
                return;
            }
            try
            {
                Step();
            }
            // A failure here must not take Rhino down: the sync stops and says why.
            catch (Exception error)
            {
                RhinoApp.WriteLine(AppLocator.AppName + " sync stopped: " + error);
                Stop("The sync stopped: " + error.Message);
            }
        }

        private void Step()
        {
            RhinoDoc doc = RhinoDoc.ActiveDoc;
            if (doc == null) return;
            if (_opening && (DateTime.UtcNow - _openingSince).TotalSeconds < 120.0) return;
            double scale = MetresPerUnit(doc);
            if (doc.RuntimeSerialNumber != _documentSerial || scale != _scale)
            {
                _documentSerial = doc.RuntimeSerialNumber;
                _scale = scale;
                _fullRequested = true;
            }
            // The application is behind (a stroke in progress there, or a large model): wait for it.
            if (Interlocked.Read(ref _pendingCharacters) > PendingLimit) return;
            if (_fullRequested)
            {
                _fullRequested = false;
                _pass = FullPass(doc);
            }
            else if (_pass == null)
            {
                if (_dirty.Count == 0 && !_definitionsDirty)
                {
                    // Everything is sent: no more ticks until the next change.
                    _timer.Stop();
                    ShowProgress();
                    return;
                }
                if (_sinceChange.ElapsedMilliseconds < DebounceMilliseconds) return;
                _pass = ChangePass(doc);
            }
            RunPass(doc, _pass);
            ShowProgress();
        }

        private static double MetresPerUnit(RhinoDoc doc)
        {
            double scale = RhinoMath.UnitScale(doc.ModelUnitSystem, UnitSystem.Meters);
            return scale > 0.0 && !double.IsInfinity(scale) ? scale : 1.0;
        }

        private Pass FullPass(RhinoDoc doc)
        {
            _sentObjects.Clear();
            _sentMeshes.Clear();
            _objectMesh.Clear();
            _dirty.Clear();
            _definitionsDirty = false;
            _commitPending = false;
            Pass pass = new Pass();
            pass.Full = true;
            pass.Commit = true;
            foreach (RhinoObject obj in doc.Objects.GetObjectList(Everything()))
            {
                pass.Ids.Enqueue(new KeyValuePair<Guid, bool>(obj.Id, true));
            }
            return pass;
        }

        private Pass ChangePass(RhinoDoc doc)
        {
            Pass pass = new Pass();
            pass.Commit = _commitPending;
            pass.Definitions = _definitionsDirty;
            _commitPending = false;
            _definitionsDirty = false;
            if (pass.Definitions)
            {
                // Every block instance is looked at again, so each block in use is exported once.
                ObjectEnumeratorSettings instances = Everything();
                instances.ObjectTypeFilter = ObjectType.InstanceReference;
                foreach (RhinoObject obj in doc.Objects.GetObjectList(instances))
                {
                    if (!_dirty.ContainsKey(obj.Id)) _dirty[obj.Id] = false;
                }
            }
            foreach (KeyValuePair<Guid, bool> entry in _dirty) pass.Ids.Enqueue(entry);
            _dirty.Clear();
            return pass;
        }

        private void RunPass(RhinoDoc doc, Pass pass)
        {
            Exporter exporter = new Exporter(doc, _scale);
            Batch batch = new Batch();
            batch.Begin = pass.Full && !pass.Started;
            pass.Started = true;
            Stopwatch clock = Stopwatch.StartNew();
            while (pass.Ids.Count > 0 && batch.Characters < BatchCharacters &&
                clock.ElapsedMilliseconds < TickBudgetMilliseconds)
            {
                KeyValuePair<Guid, bool> next = pass.Ids.Dequeue();
                Examine(doc, exporter, pass, batch, next.Key, next.Value);
            }
            if (batch.HasContent) pass.Sent = true;
            if (pass.Ids.Count == 0)
            {
                ReleaseDefinitions(batch);
                if (batch.HasContent) pass.Sent = true;
                batch.End = pass.Full;
                // One undo step in the application for the whole change, made with its last request.
                batch.Commit = pass.Commit && pass.Sent;
                _pass = null;
            }
            if (batch.HasContent || batch.Begin || batch.End || batch.Commit) Enqueue(doc, batch);
        }

        // Compares one object with what was sent for it, and adds what differs to the batch.
        private void Examine(RhinoDoc doc, Exporter exporter, Pass pass, Batch batch, Guid id, bool geometry)
        {
            RhinoObject obj = doc.Objects.FindId(id);
            if (obj == null || obj.IsInstanceDefinitionGeometry || !Exporter.Supported(obj) || !exporter.Shown(obj))
            {
                Forget(batch, id);
                return;
            }
            string own = id.ToString("D");
            string key = own;
            InstanceObject instance = obj as InstanceObject;
            if (instance != null)
            {
                InstanceDefinition definition = instance.InstanceDefinition;
                if (definition == null || definition.IsDeleted)
                {
                    Forget(batch, id);
                    return;
                }
                key = Exporter.DefinitionKey(definition);
                bool again = pass.Definitions && !pass.ExportedDefinitions.Contains(key);
                if (again || !_sentMeshes.ContainsKey(key))
                {
                    pass.ExportedDefinitions.Add(key);
                    AddMesh(batch, key, exporter.Definition(definition));
                }
            }
            else if (geometry || !_sentMeshes.ContainsKey(key))
            {
                Payload mesh = exporter.Geometry(obj);
                if (mesh == null)
                {
                    Forget(batch, id);
                    return;
                }
                AddMesh(batch, key, mesh);
            }

            Payload attributes = exporter.Attributes(obj, key);
            string sent;
            if (!_sentObjects.TryGetValue(id, out sent) || sent != attributes.Hash)
            {
                batch.Objects.Add(attributes.Json);
                batch.Characters += attributes.Json.Length;
                _sentObjects[id] = attributes.Hash;
            }
            _objectMesh[id] = key;
        }

        private void AddMesh(Batch batch, string key, Payload mesh)
        {
            string sent;
            if (_sentMeshes.TryGetValue(key, out sent) && sent == mesh.Hash) return;
            batch.Meshes.Add(mesh.Json);
            batch.Characters += mesh.Json.Length;
            _sentMeshes[key] = mesh.Hash;
        }

        // Deleted, hidden, or not shown by the application: remove it there if it was sent.
        private void Forget(Batch batch, Guid id)
        {
            string own = id.ToString("D");
            if (_sentObjects.Remove(id)) batch.Remove.Add(own);
            // The application drops an object's own mesh with the object.
            _sentMeshes.Remove(own);
            _objectMesh.Remove(id);
        }

        // Block meshes no instance uses any more are removed in the application.
        private void ReleaseDefinitions(Batch batch)
        {
            List<string> unused = null;
            HashSet<string> used = null;
            foreach (string key in _sentMeshes.Keys)
            {
                if (!key.StartsWith(Exporter.DefinitionPrefix, StringComparison.Ordinal)) continue;
                if (used == null) used = new HashSet<string>(_objectMesh.Values);
                if (used.Contains(key)) continue;
                if (unused == null) unused = new List<string>();
                unused.Add(key);
            }
            if (unused == null) return;
            foreach (string key in unused)
            {
                _sentMeshes.Remove(key);
                batch.RemoveMeshes.Add(key);
            }
        }

        private void Enqueue(RhinoDoc doc, Batch batch)
        {
            BlockingCollection<Outgoing> outbox = _outbox;
            if (outbox == null) return;
            StringBuilder json = new StringBuilder(batch.Characters + 256);
            json.Append("{\"session\":");
            Json.Text(json, _session);
            json.Append(",\"source\":");
            Json.Text(json, string.IsNullOrEmpty(doc.Name) ? "Untitled" : doc.Name);
            if (batch.Begin) json.Append(",\"begin\":true");
            Fragments(json, "meshes", batch.Meshes);
            Fragments(json, "objects", batch.Objects);
            if (batch.Remove.Count > 0) json.Append(",\"remove\":").Append(Json.TextList(batch.Remove));
            if (batch.RemoveMeshes.Count > 0) json.Append(",\"remove_meshes\":").Append(Json.TextList(batch.RemoveMeshes));
            if (batch.End) json.Append(",\"end\":true");
            if (batch.Commit) json.Append(",\"commit\":true");
            json.Append('}');
            Outgoing item = new Outgoing();
            item.Json = json.ToString();
            item.Begin = batch.Begin;
            Interlocked.Add(ref _pendingCharacters, item.Json.Length);
            outbox.Add(item);
        }

        private static void Fragments(StringBuilder json, string name, List<string> fragments)
        {
            if (fragments.Count == 0) return;
            json.Append(",\"").Append(name).Append("\":[");
            for (int index = 0; index < fragments.Count; index++)
            {
                if (index > 0) json.Append(',');
                json.Append(fragments[index]);
            }
            json.Append(']');
        }

        private void ShowProgress()
        {
            if (State != SyncState.Syncing) return;
            bool busy = _pass != null || _fullRequested || Interlocked.Read(ref _pendingCharacters) > 0;
            SetStatus(busy
                ? "Syncing..."
                : "Live - " + _appObjects.ToString(CultureInfo.InvariantCulture) + (_appObjects == 1 ? " object" : " objects"));
        }
    }
}
