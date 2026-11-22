using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using Microsoft.Win32;

namespace DrawingIntelligence.RhinoLink
{
    // Where a running Drawing Intelligence listens (app/drawing_app/agent/bridge.py writes this file).
    internal sealed class BridgeAddress
    {
        public string Root;
        public int Port;
        public string Token;
        public int ProcessId;
    }

    internal sealed class BridgeException : Exception
    {
        public BridgeException(string message) : base(message) { }
    }

    // ----------------------------------------------------------------------
    // Finding and starting the application
    // ----------------------------------------------------------------------
    internal static class AppLocator
    {
        public const string AppName = "Drawing Intelligence";
        public const string Executable = "Drawing Intelligence.exe";
        // Written beside the plug-in by rhino/install.ps1.
        public const string RootFile = "app-root.txt";
        // Keep in sync with wizard/src/AppInfo.cs.
        private const string UninstallKey =
            @"Software\Microsoft\Windows\CurrentVersion\Uninstall\valleyvarun.drawing-intelligence-blender";
        private const string DefaultFolder = "Drawing-Intelligence-Blender";
        private const string DiscoveryFile = @"runtime\config\agent-bridge.json";

        // Application folders to try, most likely first: running copies, then known installations.
        public static List<string> Roots(string remembered, string pluginFolder)
        {
            List<string> roots = new List<string>();
            foreach (string running in RunningRoots()) Add(roots, running);
            Add(roots, remembered);
            Add(roots, ReadRootFile(pluginFolder));
            Add(roots, Above(pluginFolder));
            Add(roots, Registered());
            Add(roots, Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "Programs", DefaultFolder));
            return roots;
        }

        public static bool IsApp(string root)
        {
            return File.Exists(Path.Combine(root, "app", "bootstrap.py")) &&
                (File.Exists(Path.Combine(root, Executable)) || File.Exists(Path.Combine(root, "launch.cmd")));
        }

        // The application folder for a chosen "Drawing Intelligence.exe" (the launcher, or the engine below it).
        public static string RootOf(string executable)
        {
            string folder = Path.GetDirectoryName(Path.GetFullPath(executable));
            if (string.Equals(Path.GetFileName(folder), "engine", StringComparison.OrdinalIgnoreCase))
            {
                folder = Path.GetDirectoryName(folder);
            }
            return folder != null && IsApp(folder) ? folder : null;
        }

        // The bridge of a running copy, or null. The caller still has to reach it: the file can be stale.
        public static BridgeAddress Running(IEnumerable<string> roots)
        {
            foreach (string root in roots)
            {
                BridgeAddress address = ReadDiscovery(root);
                if (address != null && Alive(address.ProcessId)) return address;
            }
            return null;
        }

        public static void Launch(string root)
        {
            string launcher = Path.Combine(root, Executable);
            ProcessStartInfo start;
            if (File.Exists(launcher) && File.Exists(Path.Combine(root, "engine", Executable)))
            {
                start = new ProcessStartInfo(launcher);
            }
            else
            {
                // A source checkout before its first run: launch.cmd prepares the engine and the launcher.
                start = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "cmd.exe"),
                    "/c \"\"" + Path.Combine(root, "launch.cmd") + "\"\"");
            }
            start.WorkingDirectory = root;
            start.UseShellExecute = false;
            // The application starts as it does from its shortcut, without Rhino's additions to the environment.
            start.EnvironmentVariables.Remove("PYTHONHOME");
            start.EnvironmentVariables.Remove("PYTHONPATH");
            string path = SystemPath();
            if (path != null) start.EnvironmentVariables["PATH"] = path;
            using (Process.Start(start))
            {
            }
        }

        private static string SystemPath()
        {
            try
            {
                string machine = Environment.GetEnvironmentVariable("PATH", EnvironmentVariableTarget.Machine);
                string user = Environment.GetEnvironmentVariable("PATH", EnvironmentVariableTarget.User);
                if (string.IsNullOrEmpty(machine)) return null;
                return string.IsNullOrEmpty(user) ? machine : machine.TrimEnd(';') + ";" + user;
            }
            catch (System.Security.SecurityException)
            {
                return null;
            }
        }

        private static void Add(List<string> roots, string root)
        {
            if (string.IsNullOrWhiteSpace(root)) return;
            string full;
            try
            {
                full = Path.GetFullPath(root.Trim()).TrimEnd('\\');
                if (!IsApp(full)) return;
            }
            catch (ArgumentException)
            {
                return;
            }
            catch (NotSupportedException)
            {
                return;
            }
            catch (IOException)
            {
                return;
            }
            foreach (string known in roots)
            {
                if (string.Equals(known, full, StringComparison.OrdinalIgnoreCase)) return;
            }
            roots.Add(full);
        }

        // Folders of running copies: the engine is <root>\engine\Drawing Intelligence.exe.
        private static List<string> RunningRoots()
        {
            List<string> roots = new List<string>();
            foreach (Process process in Process.GetProcessesByName(AppName))
            {
                try
                {
                    string folder = Path.GetDirectoryName(process.MainModule.FileName);
                    if (string.Equals(Path.GetFileName(folder), "engine", StringComparison.OrdinalIgnoreCase))
                    {
                        folder = Path.GetDirectoryName(folder);
                    }
                    if (folder != null) roots.Add(folder);
                }
                catch (Win32Exception)
                {
                }
                catch (InvalidOperationException)
                {
                }
                catch (NotSupportedException)
                {
                }
                finally
                {
                    process.Dispose();
                }
            }
            return roots;
        }

        private static string ReadRootFile(string pluginFolder)
        {
            try
            {
                string file = Path.Combine(pluginFolder, RootFile);
                return File.Exists(file) ? File.ReadAllText(file).Trim() : null;
            }
            catch (IOException)
            {
                return null;
            }
            catch (UnauthorizedAccessException)
            {
                return null;
            }
        }

        // A plug-in built inside the application folder (rhino\dist) finds that folder above it.
        private static string Above(string pluginFolder)
        {
            DirectoryInfo folder = new DirectoryInfo(pluginFolder);
            for (int depth = 0; folder != null && depth < 6; depth++, folder = folder.Parent)
            {
                if (IsApp(folder.FullName)) return folder.FullName;
            }
            return null;
        }

        private static string Registered()
        {
            try
            {
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(UninstallKey))
                {
                    return key == null ? null : key.GetValue("InstallLocation") as string;
                }
            }
            catch (System.Security.SecurityException)
            {
                return null;
            }
            catch (UnauthorizedAccessException)
            {
                return null;
            }
        }

        private static BridgeAddress ReadDiscovery(string root)
        {
            try
            {
                string file = Path.Combine(root, DiscoveryFile);
                if (!File.Exists(file)) return null;
                Dictionary<string, object> data = Json.Object(Json.Parse(File.ReadAllText(file)));
                object port = Json.Get(data, "port");
                object pid = Json.Get(data, "pid");
                string token = Json.Get(data, "token") as string;
                if (!(port is double) || !(pid is double) || string.IsNullOrEmpty(token)) return null;
                BridgeAddress address = new BridgeAddress();
                address.Root = root;
                address.Port = (int)(double)port;
                address.ProcessId = (int)(double)pid;
                address.Token = token;
                return address;
            }
            catch (IOException)
            {
                return null;
            }
            catch (UnauthorizedAccessException)
            {
                return null;
            }
            catch (FormatException)
            {
                return null;
            }
        }

        private static bool Alive(int processId)
        {
            try
            {
                using (Process process = Process.GetProcessById(processId))
                {
                    return !process.HasExited;
                }
            }
            catch (ArgumentException)
            {
                return false;
            }
            catch (InvalidOperationException)
            {
                return false;
            }
            catch (Win32Exception)
            {
                // It exists but belongs to another user.
                return true;
            }
        }
    }

    // ----------------------------------------------------------------------
    // One connection to the application's bridge: a JSON line out, a JSON line back
    // ----------------------------------------------------------------------
    internal sealed class BridgeClient : IDisposable
    {
        private readonly TcpClient _client;
        private readonly NetworkStream _stream;
        private readonly StreamReader _reader;
        private readonly string _token;
        private int _next;

        public BridgeClient(BridgeAddress address)
        {
            _token = address.Token;
            _client = new TcpClient();
            _client.NoDelay = true;
            _client.Connect(IPAddress.Loopback, address.Port);
            _stream = _client.GetStream();
            _reader = new StreamReader(_stream, new UTF8Encoding(false));
        }

        // Milliseconds to wait for a reply; 0 waits for as long as the application takes.
        public int ReplyTimeout
        {
            set { _stream.ReadTimeout = value > 0 ? value : System.Threading.Timeout.Infinite; }
        }

        // Sends one request with `parameters` as its JSON object and returns the result object.
        public Dictionary<string, object> Request(string method, string parameters)
        {
            _next++;
            StringBuilder line = new StringBuilder(parameters.Length + 160);
            line.Append("{\"token\":");
            Json.Text(line, _token);
            line.Append(",\"id\":").Append(_next.ToString(CultureInfo.InvariantCulture));
            line.Append(",\"method\":");
            Json.Text(line, method);
            line.Append(",\"params\":").Append(parameters).Append("}\n");
            byte[] bytes = Encoding.UTF8.GetBytes(line.ToString());
            _stream.Write(bytes, 0, bytes.Length);
            _stream.Flush();
            string reply = _reader.ReadLine();
            if (reply == null) throw new IOException(AppLocator.AppName + " closed the connection.");
            Dictionary<string, object> data;
            try
            {
                data = Json.Object(Json.Parse(reply));
            }
            catch (FormatException error)
            {
                throw new IOException("The reply could not be read.", error);
            }
            Dictionary<string, object> failure = Json.Get(data, "error") as Dictionary<string, object>;
            if (failure != null) throw new BridgeException(Json.Get(failure, "message") as string ?? "The request failed.");
            return Json.Object(Json.Get(data, "result"));
        }

        public void Dispose()
        {
            _reader.Dispose();
            _stream.Dispose();
            _client.Close();
        }
    }
}
