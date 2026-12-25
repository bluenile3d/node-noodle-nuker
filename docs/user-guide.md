# Node Noodle Nuker - User Guide

Node Noodle Nuker cleans up the layout of Geometry Nodes, shader, and compositor trees inside Blender's normal node editors. Most trees can be cleaned with the default settings and one button.

[Install](#installation) · [Before and after](#before-and-after) · [Modes](#choosing-a-cleanup-mode) · [Keep one Group Input](#keep-a-single-group-input) · [Colours](#colours-and-shared-controls) · [Other preferences](#other-preferences) · [FAQ](faq.md)

## Installation

1. Download [`node_noodle_nuke-0.9.0.zip`](https://github.com/bluenile3d/node-noodle-nuker/releases/download/v0.9.0/node_noodle_nuke-0.9.0.zip). Keep the ZIP intact. Do not use GitHub's **Code > Download ZIP** source archive.
2. In Blender, open **Edit > Preferences > Get Extensions**.
3. Open the menu in the upper-right corner and choose **Install from Disk**.
4. Select the release ZIP and complete the installation. Enable the extension if it is not enabled automatically.
5. Open a Geometry Nodes editor, Shader Editor, or Compositor with an editable node tree.

Version 0.9.0 requires Blender 5.2 or later and was tested in Blender 5.3. The ZIP filename still uses `node_noodle_nuke`; this is the extension's internal identifier, not a different product.

## Your first cleanup

1. Open the object, material, or scene whose nodes you want to arrange.
2. Navigate to the tree you want to clean. If it is inside a node group, select the group and press **Tab** to enter it.
3. Right-click an empty part of the node editor and choose **Clean Up Entire Node Tree**.
4. Wait for cleanup to finish. Press **Home** over the editor to frame all nodes if needed.
5. Check the layout and the evaluated result before saving. Press **Ctrl+Z** over the editor to undo the operation.

The same command is available from the editor's **Node** menu and **F3** search.

[![The node editor context menu with Clean Up Entire Node Tree.](images/context-menu.png)](images/context-menu.png)

## Before and after

### Shader Editor: shared noise controls

| Before | After Full Cleanup |
| --- | --- |
| [![An original shader group with overlapping noise and math nodes and long wires from one Group Input.](images/cleanup-before.png)](images/cleanup-before.png) | [![The same shader group after Full Cleanup, with separated branches, local Group Inputs, and matching colours for Strength and Offset.](images/cleanup-after.png)](images/cleanup-after.png) |

Follow **Strength** and **Offset** through the three branches. Each control has its own colour, even when it appears in more than one place. All three examples use the default Full Cleanup settings, with no manual rearrangement afterwards. Click an image to see it at full size.

### Geometry Nodes: three columns

The three cylinders share **Height** and **Radius**. After cleanup, follow any blue Height input through Multiply to a cylinder's Depth. The orange Radius input connects directly to that cylinder. Each branch ends at the same Join Geometry node.

| Before | After Full Cleanup |
| --- | --- |
| [![Overlapping cylinders and transforms connected to one Group Input.](images/geometry-before.png)](images/geometry-before.png) | [![Three branches with matching Height and Radius inputs feeding Join Geometry.](images/geometry-after.png)](images/geometry-after.png) |

### Compositor: two blur sizes

Here, one image feeds two Blur nodes. Each branch has its own Multiply node before the two results meet at Add. Stacking the branches vertically lets you compare the blur sizes and weights side by side with their connections.

| Before | After Full Cleanup |
| --- | --- |
| [![Two overlapping Blur nodes obscure their connections.](images/compositor-before.png)](images/compositor-before.png) | [![Two separate Blur and Multiply paths meet at Add before Group Output.](images/compositor-after.png)](images/compositor-after.png) |

## Which nodes are affected?

Cleanup applies to the **whole tree currently open in the editor**, regardless of selection. It does not automatically enter and clean every nested group.

A node group shared by several objects or materials is still one datablock. Cleaning it changes the arrangement seen by all its users. Make a single-user copy first if you need an independent version.

## Choosing a cleanup mode

Open **Edit > Preferences > Add-ons** and expand **Node Noodle Nuker**. These defaults apply across files. If you have disabled automatic preference saving, save your preferences before quitting Blender.

[![The add-on preferences with the default Full Cleanup options.](images/preferences.png)](images/preferences.png)

To adjust a single run, press **F9** immediately after cleanup. Adjust Last Operation shows options for the current tree without changing your defaults.

[![Adjust Last Operation for the shader example.](images/adjust-cleanup.png)](images/adjust-cleanup.png)

### Full Cleanup

**Full Cleanup** is the default. It arranges nodes and applies the enabled options for local inputs, colours, reroutes, and Group Input output visibility.

Use it for imported, generated, or hand-built trees that need more than a change of position.

### Layout Only

**Layout Only** moves nodes without changing connections, colours, or socket visibility. It does not create local input nodes or remove reroutes.

Use it when you want to keep the graph's existing structure. The other options are hidden in this mode; their values are retained for the next Full Cleanup.

Selecting Layout Only does not reverse changes from an earlier Full Cleanup. Use Undo to return to the earlier state.

## Local Group Inputs

### Create Local Group Inputs

Enabled by default. When a Group Input feeds distant nodes, cleanup can create nearby Group Input copies to shorten those connections.

These are different access points to the **same group input**, not independent values. A change to that input still reaches every connected branch. Copies are created where useful, rather than for every wire.

### Keep a single Group Input

1. Expand **Node Noodle Nuker** in **Preferences > Add-ons**.
2. Turn off **Create Local Group Inputs**.
3. Run **Clean Up Entire Node Tree**.

Starting with one Group Input keeps that node count. Some longer wires may remain because the controls stay together.

This setting does not merge copies that already exist. To compare both approaches, undo the previous cleanup, turn the setting off, and run cleanup again.

## Colours and shared controls

### Match Group Input Colours

Enabled by default. Group Input nodes exposing the same single connected interface output receive the same body colour. In the example above, the **Strength** copies match each other, and the **Offset** copies use a different colour.

Matching follows the input's identity, not its name, socket type, or current value. Two unrelated controls both set to `0.5` are not treated as one control.

A Group Input with several connected outputs is not assigned one matching colour: a single node body cannot represent several different controls. Existing artist colours also take priority when **Preserve Existing Colours** is enabled.

### Highlight Shared Sources

Disabled by default. Enable it to colour output-only source nodes that feed more than one other node. This can help identify shared Value, RGB, Integer, String, or other output-only controls.

This option colours the source node. It does not colour its wires or destination nodes, and it does not duplicate editable values. Two separate Value nodes remain independent even when their numbers match.

### Remove automatic colours

Turn off the relevant colour option, then run **Full Cleanup** again. The add-on restores the previous appearance of colours it still manages. Turning off a checkbox alone does not recolour the tree immediately.

Manual colour edits are preserved. **Layout Only** leaves all colours unchanged. Trees with animation or drivers skip automatic colouring as a safety precaution.

## Other preferences

All four settings below are enabled by default and apply only to Full Cleanup.

### Preserve Existing Colours

Keep custom colours already assigned by an artist. Colours previously applied by Node Noodle Nuker can still be updated.

Turn this off only when you want the enabled colour features to replace existing colours on eligible controls. It does not recolour every node in the tree.

### Simplify Reroutes

Bypass plain reroutes when the connections can be preserved and readability checks accept the result. Labelled, coloured, annotated or unfinished paths are retained. Other reroutes may remain when removal is unsafe or makes the layout worse.

Turn this off to retain existing routing. Cleanup does not add new reroute highways.

### Hide Unused Group Sockets

Keep connected Group Input nodes open and hide their unused outputs. This makes local controls easier to read without collapsing them into hidden nodes.

It affects Group Input outputs only, not every unused socket in the graph. Turning it off leaves existing socket visibility alone; it does not reveal outputs hidden by an earlier cleanup.

### Create Local Position / Index Nodes

Allow nearby copies of Position and Index field nodes in Geometry Nodes. These nodes can be repeated where their fields are used without creating independent editable values.

This is separate from **Create Local Group Inputs**. Turn both options off if you do not want either kind of local copy. Arbitrary Value, RGB, and String nodes are not duplicated by this setting.

## Reviewing a result

Look for clear left-to-right dependencies, readable branches, and controls close to their users. A tall stack is not necessarily a problem: independent branches at the same stage can be easier to follow in a column.

Frames retain their contents. Complex frame arrangements, cycles, and heavily shared sources can limit how compact a layout becomes. Cleanup may leave some backward links, long wires, or overlaps where it cannot find a safe improvement.

The add-on checks candidate layouts and can keep the previous arrangement or fall back to layout-only changes when a more extensive cleanup is worse. A message that no safe improvement was found does not mean the tree is perfectly organised.

Node Noodle Nuker is a readability tool. It does not simplify the underlying calculations or promise faster renders.

### Stop or undo cleanup

Press **Esc** to request a stop. Blender may need to finish the current stage before responding. Completed changes are kept; stopping is not the same as reverting.

Use **Undo** to restore the operation. Larger trees can take longer, so review the status before starting another cleanup. Change options before running the operation; changes made while it is running do not alter that run.

## Troubleshooting and support

See the [FAQ](faq.md) for unavailable controls, colour differences, shared groups, and layouts that still need attention.

[Report a problem on GitHub](https://github.com/bluenile3d/node-noodle-nuker/issues). Include your Blender and Node Noodle Nuker versions, operating system, node editor type, cleanup mode, changed options, and steps to reproduce it. A small example and before-and-after screenshots are especially useful. Only share files you can make public.
