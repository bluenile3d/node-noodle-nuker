# Node Noodle Nuker

[**Download the Blender add-on (0.9.0)**](https://github.com/bluenile3d/node-noodle-nuker/releases/download/v0.9.0/node_noodle_nuke-0.9.0.zip) · [User guide](docs/user-guide.md) · [FAQ](docs/faq.md) · [Report a problem](https://github.com/bluenile3d/node-noodle-nuker/issues)

![Node Noodle Nuker by BLUE NILE 3D. Two overlapping blur branches in Blender's Compositor, before and after Full Cleanup.](docs/images/node-noodle-nuker.png)

A free Blender add-on for **Geometry Nodes**, the **Shader Editor** and the **Compositor**. Right-click to separate overlapping nodes, arrange branches from left to right and bring shared controls closer to where you use them.

## Install

Requires **Blender 5.2 or later**. Tested in Blender 5.3 on Windows.

1. Download [`node_noodle_nuke-0.9.0.zip`](https://github.com/bluenile3d/node-noodle-nuker/releases/download/v0.9.0/node_noodle_nuke-0.9.0.zip) and leave it zipped. GitHub's **Code > Download ZIP** is the source code, not the installable add-on.
2. In Blender, open **Edit > Preferences > Get Extensions**.
3. Open the menu at the top right, choose **Install from Disk**, then select the ZIP. Enable **Node Noodle Nuker** if Blender hasn't already done so.

## Clean up a tree

Right-click an empty part of the node editor and choose **Clean Up Entire Node Tree**. You can also find it in the **Node** menu or with **F3**.

The command works on the **entire open tree**, regardless of selection. To clean the inside of a node group, enter it with **Tab** first. Press **Home** to see the result and **Ctrl+Z** to undo.

| Before | After Full Cleanup |
| --- | --- |
| [![Overlapping cylinders and long wires from one Group Input](docs/images/geometry-before.png)](docs/images/geometry-before.png) | [![Three separate branches with local Height and Radius inputs feeding Join Geometry](docs/images/geometry-after.png)](docs/images/geometry-after.png) |

In this example, all three blue **Height** nodes still read the same group input. Change Height once and all three cylinders respond.

- **Full Cleanup** (default) can create local inputs, match their colours, hide unused Group Input outputs and simplify plain reroutes.
- **Layout Only** moves nodes without changing connections, colours or socket visibility.

Press **F9** immediately after cleanup to adjust that run. Set your defaults under **Edit > Preferences > Add-ons > Node Noodle Nuker**. See the [illustrated guide](docs/user-guide.md) for all options, including how to keep a single Group Input.

## Build from source

With Blender on your PATH, run this from the repository root:

```sh
blender --command extension build --source-dir ./node_noodle_nuke --output-dir .
```

## Licence

Created and maintained by **BLUE NILE 3D**. The add-on is free software under the [GNU General Public License, version 3 or later](LICENSE).
