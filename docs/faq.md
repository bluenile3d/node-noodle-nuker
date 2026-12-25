# Node Noodle Nuker - FAQ

[Installation](#installation-and-access) · [Scope and results](#scope-and-results) · [Local inputs and colours](#local-inputs-and-colours) · [Settings and support](#settings-stopping-and-support)

## Installation and access

### Which Blender versions are supported?

Version 0.9.0 requires Blender 5.2 or later. This release was tested in Blender 5.3.

### Where is the panel?

There is no sidebar panel in 0.9.0. Right-click in the Geometry Nodes editor, Shader Editor, or Compositor and choose **Clean Up Entire Node Tree**.

The same command is in the **Node** menu and **F3** search. Check that the extension is enabled in Preferences.

### Why is the command missing?

The editor needs a non-empty, editable tree. Select the appropriate object or material, or open the scene's compositor tree. The command is hidden on linked, read-only trees and while a cleanup is running on that tree.

### Why does the ZIP name say node_noodle_nuke?

The product is called Node Noodle Nuker. The extension keeps its original internal identifier so existing installations can be updated without becoming a second add-on.

## Scope and results

### Does cleanup affect only selected nodes?

No. It affects the whole tree open in the editor. Selection does not limit the operation.

### Does it clean every group inside a tree?

No. Enter the group you want to clean, then run the operator there. Nested groups are not recursively cleaned.

### Will other objects using this group be affected?

Yes. They use the same node group datablock, so they see the same arrangement. Make a single-user copy before cleanup if you want a separate version.

### Will it change my material, geometry, or composite?

The cleanup is designed to preserve the evaluated result. Full Cleanup can rewire supported reroutes and create equivalent local input or field nodes; unusual or unsafe cases are skipped. Review your result before saving and use Undo if something changes unexpectedly.

Choose **Layout Only** when you want positions to change without changing connections, colours, or socket visibility.

### Why are some wires still long, or some nodes still overlapping?

Shared sources, frame boundaries, cycles, and complex dependencies can restrict a layout. The add-on may keep part of the original structure when it cannot find a safe improvement. Try comparing Full Cleanup with Layout Only, starting from the same original tree. A final manual adjustment can still be useful.

### Why does it say no safe improvement was found when my tree is messy?

The message means the attempted changes did not pass the cleanup checks. It is not a judgement that the original graph is already well organised. Keep a copy of the original and share a small example when reporting the issue.

### Why did cleanup make a tall column?

Parallel branches can belong at the same stage in the graph. A vertical stack keeps them together without making unrelated nodes look like a sequential chain. Height alone does not mean the layout is wrong.

### Why were some reroutes kept?

Check that **Simplify Reroutes** is enabled in **Full Cleanup**. Labelled, coloured and unfinished paths are kept. Other reroutes can remain when bypassing them is unsafe or reduces readability.

### Does cleanup make renders faster?

No performance improvement is promised. It organises the graph for people to read; it does not optimise the calculations performed by the tree.

## Local inputs and colours

### Can I keep one Group Input node?

Yes. Turn off **Create Local Group Inputs** before cleanup. This keeps the existing Group Input count, rather than creating nearby copies. It does not merge existing copies into one.

### Do local Group Inputs become independent controls?

No. They expose the same group interface inputs. Changing a shared input still affects every branch connected to it.

### Why were Position or Index nodes copied when local Group Inputs were disabled?

They have a separate setting: **Create Local Position / Index Nodes**. Turn it off too if you do not want those field nodes copied.

### Why are two controls with the same value different colours?

Colour matching follows control identity, not equal numbers or matching names. Two independent Value nodes set to `0.5` remain independent controls. **Highlight Shared Sources** helps distinguish them rather than implying they are linked.

### Why was a Group Input not given a matching colour?

It may expose several connected outputs, have an existing custom colour protected by **Preserve Existing Colours**, or belong to a tree with animation or drivers. Matching applies to eligible Group Inputs with one connected interface output.

### Why did a shared Value or String node stay its original colour?

**Highlight Shared Sources** is off by default. Enable it and run Full Cleanup. The source must have no inputs and feed more than one distinct node. Protected artist colours and animated or driven trees can also prevent automatic colouring.

### Can I remove the colours added by the add-on?

Turn off **Match Group Input Colours**, **Highlight Shared Sources**, or both, then run Full Cleanup. The previous appearance is restored for colours the add-on still manages. Manual colour changes are kept. Layout Only does not remove colours.

### Are the colours a replacement for socket names?

No. They are a visual aid. Large trees can contain similar-looking colours, and preserved artist colours may differ between copies. Use the socket names and connections to confirm which control a node exposes.

### Can I hide unused sockets on every node?

Not with this option. **Hide Unused Group Sockets** only tidies Group Input outputs. Turning it off prevents that cleanup on the next run; it does not unhide sockets already hidden.

## Settings, stopping, and support

### Are my settings remembered?

Set defaults in **Edit > Preferences > Add-ons > Node Noodle Nuker**. They apply across scenes and files. Press **F9** immediately after cleanup to adjust that operation without changing your defaults.

### Why are some options hidden?

**Layout Only** hides options that change structure, colours, or visibility. **Full Cleanup** restores them. F9 also hides controls that do not apply to the current editor or group.

### Does Esc undo the cleanup?

No. Esc requests a stop and keeps completed changes. Use **Undo** to restore the operation. Blender may need to finish a stage before it can respond to the stop request.

### What should I include in a bug report?

[Open an issue on GitHub](https://github.com/bluenile3d/node-noodle-nuker/issues) and include the following. Issues are public, so only attach files and images you can share.

- Blender version, add-on version, and operating system.
- Whether the tree is Geometry Nodes, shader, or compositor.
- The cleanup mode and any options changed from their defaults.
- Steps to reproduce the problem and the full error message, if present.
- Before-and-after screenshots showing the affected nodes.
- A small blend file that reproduces the issue, with the tree attached to an object, material, or scene so it is easy to open.

See the [User Guide](user-guide.md) for installation and the full settings reference.
