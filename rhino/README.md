# Rhino plug-in: live sync to Drawing Intelligence

A Rhino plug-in with one panel: the Drawing Intelligence logo and one button. Press play and the Rhino document appears in Drawing Intelligence and follows every change you make in Rhino. Press the button again to stop. If Drawing Intelligence is not open, play opens it first.

Windows, Rhino 7 or newer. One plug-in file works in Rhino 7, 8, and later.

## Install

Close Rhino, then run:

```powershell
powershell -ExecutionPolicy Bypass -File .\rhino\install.ps1
```

This builds `rhino\dist\DrawingIntelligence.rhp` if it is missing and installs it as a Rhino package for the current user, for every installed Rhino from 7 on (`-Versions 8` or `-Versions 7,8` chooses). Rhino loads it the next time it starts. `-Uninstall` removes it. Nothing is written outside `%APPDATA%\McNeel\Rhinoceros\packages`.

Building needs Rhino on the same computer, because the plug-in is compiled against Rhino's own `RhinoCommon.dll` with the C# compiler included in Windows: `rhino\build.ps1`. The built file is not kept in Git.

## Use

- **`DrawingIntelligence`** opens the panel. The first time, the plug-in asks Rhino to add it as a tab beside Layers; Rhino 8 does not do that and opens it as a floating panel instead. Dock it where you like: Rhino reopens it where you left it.
- **Play** starts the sync. The line under the button shows what is happening: `Starting Drawing Intelligence...`, `Syncing...`, then `Live - 132 objects`.
- **Stop** ends it. What was synced stays in the drawing.
- **`DrawingIntelligenceSync`** is the same button as a command, for an alias or a toolbar button.

In Drawing Intelligence the model is in a **Rhino** group in Clayers, with a sub-group for each Rhino layer. Draw on it with **Draw on objects**, or hide and lock layers there.

## What is synced

| In Rhino | In Drawing Intelligence |
| --- | --- |
| Surfaces, polysurfaces, extrusions, SubD, meshes | Meshes with Rhino's own shading, and the surface edges as lines |
| Curves | Lines |
| Points and point clouds | Points |
| Block instances, nested blocks included | Objects that share one mesh per block |
| Layers | Groups below **Rhino**, nested like the layers |
| Display colour, or the render material's colour and transparency | The object's colour |
| Model units | Converted to the drawing's units (a 3000 mm wall is 3 m) |

Only what is visible in Rhino is synced: hiding an object or turning a layer off removes it from the drawing, and showing it brings it back.

Not synced: annotations, text, dimensions, hatches, lights, clipping planes, Grasshopper previews, textures, and per-face colours. Curves are drawn in the drawing's line colour, not their own. A change to the document's mesh settings reaches an object only when that object changes next; stop and play sends everything again.

## How it behaves

- **Only changes are sent.** While the Rhino document is unchanged, the plug-in does nothing: no timer runs and nothing is exported. A change is sent about 0.15 s after it is made, and only the objects that changed. An object whose content is the same as last time is not sent again.
- **Rhino is the source.** The sync goes one way. A synced object you move or delete in Drawing Intelligence is put back the next time Rhino sends it; strokes you draw there are yours and are never touched.
- **Undo.** Each change in Rhino is one undo step in Drawing Intelligence. If you undo past it there, the plug-in puts the model back within a moment, so the drawing always shows the Rhino document. That step then does nothing visible: press Ctrl+Z again to reach your own earlier step.
- **Other drawings.** Opening another drawing, or starting a new one, while the sync runs sends the model into it.
- **Closing.** If Drawing Intelligence is closed, the sync stops and the button returns to play. Another Rhino that presses play takes the sync over, and the first one stops.
- **Large models.** The first sync exports in short slices, so Rhino stays usable; objects appear in the drawing as they arrive. Rhino makes a render mesh for any object that has none yet, which is the slow part for a model that was never shaded.

## Sketch here, build in Rhino

The assistant chat in Drawing Intelligence can work in Rhino too, through McNeel's own Rhino MCP server, with whichever assistant is chosen there (Claude Code, Codex, or Antigravity; the text below says Claude for all three). The model goes from Rhino to the drawing through this plug-in; what Claude builds goes into Rhino through the MCP server, and comes back to the drawing with the sync:

```
Rhino ── this plug-in (live sync) ──► Drawing Intelligence ── you sketch ── assistant chat
  ▲                                                                              │
  └──────────── rhino-mcp-router.exe (McNeel's Rhino MCP) ◄──────────────────────┘
```

**Set up once.** In Rhino 8, run `PackageManager`, install **Rhino-MCP-Platform**, and restart Rhino. Nothing is set up in Drawing Intelligence: each time a chat starts, the app looks for the package's router under `%APPDATA%\McNeel\Rhinoceros\packages` and gives it to the assistant as the `rhino` MCP server. The chat's model menu then shows **Rhino MCP: connected** (with Antigravity, which does not report its servers, **Rhino MCP: installed**); click the line for details. A chat that was open before the package was installed gets it after **New chat**.

**In each Rhino session, start Rhino's MCP server:** run `MCPStart` in Rhino and press Enter to accept the port. Until then the Rhino MCP cannot see that Rhino. The Rhino MCP plug-in also has a **Load MCP server at startup** option, which does this by itself. If you forget, nothing goes wrong: after about 20 seconds (Rhino announces its MCP server every 15), Claude's first Rhino call comes back saying that the MCP server is not running in the Rhino that syncs, and Claude tells you to run `MCPStart`. No other Rhino is used or opened instead.

**Use.**

1. Press play in this panel, so the model is in the drawing, and run `MCPStart` if this Rhino has not started its MCP server yet.
2. Sketch over the model in Drawing Intelligence with any stroke tool.
3. Ask in the chat, for example *"Look at my sketch and build that roof in Rhino"* or *"Make the wall I drew, 3 m high, in Rhino."*

Claude looks at the viewport, reads the strokes' centre lines as 3D points, and builds clean geometry in Rhino where the sketch is. The sketch is a guide, not a tracing: wobbly lines become straight edges, arcs, and closed profiles. The result appears in the drawing through the sync a moment later, and Claude compares it with the sketch. Your strokes stay.

**Approval.** Reading Rhino (objects, layers, selection, a picture of the viewport) and changing what Rhino shows or selects need no approval. Everything that runs a script or a command in Rhino, opens or saves a file, or edits a Grasshopper canvas asks first, showing the script; **Allow for chat** allows that tool for the rest of the chat.

**Which Rhino.** While the sync plays, Claude's Rhino tools act on the Rhino that is syncing, however many Rhinos are open: the app knows which Rhino process the sync comes from and sends each call there. On its own, McNeel's router would pick one of the open Rhinos, or open a new, empty Rhino when none has its MCP server running; the app prevents both while a sync is live. Claude can still work in another Rhino when you ask for that. If nothing is syncing and several Rhinos are open, Claude asks which one you mean.

**Units.** The drawing and Rhino share one origin and the same axes. The drawing's tools work in metres; Claude converts to the Rhino document's units inside each script, so a 3 m line drawn here is 3000 units long in a millimetre document.

**Limits.** McNeel's Rhino MCP needs Rhino 8 or newer; Rhino 7 can sync but cannot be built in. If the sync is stopped, Claude still builds in Rhino, but the result shows here only after play. Claude reads strokes (paint, pipe, Sketch Mesh lines, Grease Pencil), not printed or extruded shapes, for which it has their sizes and the viewport picture.

## How it finds the application

Play connects to a running Drawing Intelligence, or starts one, from the first of these that exists:

1. a running copy,
2. the copy it connected to last time,
3. the folder named in `app-root.txt` beside the plug-in (written by `install.ps1`),
4. a folder above the plug-in file,
5. the installation registered by the setup wizard, or its default folder.

If none is found, it asks once for `Drawing Intelligence.exe` and remembers the answer.

## How it works

```
Rhino events ── changed ids ── timer (only while something is pending) ── Exporter ── sender thread
                                                                                          │ rhino_sync
      watcher thread ◄── rhino_wait (answered when something must be sent again) ──► the app's bridge
```

`src/SyncSession.cs` holds the sync: Rhino's document events mark object ids, a timer started by the first mark exports them for at most 30 ms per tick, and a background thread sends the requests to the application's local bridge (`app/drawing_app/agent/bridge.py`, 127.0.0.1 with the session token from `runtime/config/agent-bridge.json`). A second connection keeps one `rhino_wait` request open; the application answers it only when it needs something again. `src/Exporter.cs` turns objects into the request entries described in `app/drawing_app/rhino/payload.py`; `src/AppLink.cs` finds and starts the application; `src/SyncPanel.cs` is the panel. The receiving side is `app/drawing_app/rhino/`.
