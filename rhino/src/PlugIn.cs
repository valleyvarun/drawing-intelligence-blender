using System.Reflection;
using System.Runtime.InteropServices;
using Rhino;
using Rhino.Commands;
using Rhino.PlugIns;
using Rhino.UI;

[assembly: AssemblyTitle("Drawing Intelligence")]
[assembly: AssemblyDescription("Live sync from Rhino to the Drawing Intelligence app.")]
[assembly: AssemblyProduct("Drawing Intelligence")]
[assembly: AssemblyCompany("valleyvarun")]
[assembly: AssemblyCopyright("valleyvarun")]
[assembly: AssemblyVersion("0.2.0.0")]
[assembly: AssemblyFileVersion("0.2.0.0")]
[assembly: ComVisible(false)]
// The plug-in's id in Rhino.
[assembly: Guid("c71f889e-2662-4479-92db-1f5e1b0c1c25")]
[assembly: PlugInDescription(DescriptionType.Organization, "valleyvarun")]
[assembly: PlugInDescription(DescriptionType.WebSite, "https://github.com/valleyvarun/drawing-intelligence-blender")]
[assembly: PlugInDescription(DescriptionType.Icon, "DrawingIntelligence.RhinoLink.app.ico")]

namespace DrawingIntelligence.RhinoLink
{
    // ----------------------------------------------------------------------
    // Rhino plug-in: registers the panel; the sync itself is SyncSession
    // ----------------------------------------------------------------------
    public class DrawingIntelligencePlugIn : PlugIn
    {
        public static DrawingIntelligencePlugIn Instance { get; private set; }

        public DrawingIntelligencePlugIn()
        {
            Instance = this;
        }

        // Loaded with Rhino, so the panel is in the panel list and reopens where it was left.
        public override PlugInLoadTime LoadTime
        {
            get { return PlugInLoadTime.AtStartup; }
        }

        protected override LoadReturnCode OnLoad(ref string errorMessage)
        {
            Panels.RegisterPanel(this, typeof(SyncPanel), AppLocator.AppName, Resources.Icon(), PanelType.System);
            return LoadReturnCode.Success;
        }

        protected override void OnShutdown()
        {
            SyncSession.Instance.Stop("");
            base.OnShutdown();
        }
    }

    // Opens the panel.
    [Guid("1433ef4d-345d-4e8a-8093-f266c894dda0")]
    public class DrawingIntelligenceCommand : Command
    {
        private const string PlacedSetting = "PanelPlaced";

        public override string EnglishName
        {
            get { return "DrawingIntelligence"; }
        }

        protected override Result RunCommand(RhinoDoc doc, RunMode mode)
        {
            System.Guid panel = typeof(SyncPanel).GUID;
            // The first time, it becomes a tab beside Layers; afterwards Rhino reopens it where it was left.
            Rhino.PersistentSettings settings = PlugIn.Settings;
            if (settings.GetBool(PlacedSetting, false) || !Panels.OpenPanelAsSibling(panel, PanelIds.Layers))
            {
                Panels.OpenPanel(panel);
            }
            if (!settings.GetBool(PlacedSetting, false))
            {
                settings.SetBool(PlacedSetting, true);
                PlugIn.SaveSettings();
            }
            return Result.Success;
        }
    }

    // The play/stop button as a command, for aliases, toolbar buttons, and scripts.
    [Guid("298517aa-f99e-48b9-9a64-43064b316f64")]
    public class DrawingIntelligenceSyncCommand : Command
    {
        public override string EnglishName
        {
            get { return "DrawingIntelligenceSync"; }
        }

        protected override Result RunCommand(RhinoDoc doc, RunMode mode)
        {
            SyncSession session = SyncSession.Instance;
            session.Toggle();
            RhinoApp.WriteLine(session.State == SyncState.Stopped
                ? AppLocator.AppName + " sync stopped."
                : AppLocator.AppName + " sync started.");
            return Result.Success;
        }
    }
}
