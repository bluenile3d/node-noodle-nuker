"""Node Noodle Nuker. Created and maintained by BLUE NILE 3D."""

import math
import statistics
import time
import colorsys
import uuid
from collections import defaultdict

import bpy

# Quick settings. These are also the defaults used by the extension.
CLEANUP_PRESET = "DEEP"  # SAFE moves nodes only; DEEP also shortens shared inputs.
CLEAR_REROUTE_NODES = True  # Reconnect supported reroute paths directly.
LOCALIZE_GROUP_INPUT_WIRES = True  # Put distant Group Inputs beside their consumers.
DUPLICATE_SHARED_SOURCE_NODES = True  # Only stateless Position and Index fields.
HIDE_UNUSED_GROUP_INPUT_SOCKETS = True  # Keep local inputs open, but hide unused outputs.
MATCH_GROUP_INPUT_COLOURS = True  # Same connected interface output, same node colour.
HIGHLIGHT_SHARED_SOURCES = False  # Highlight output-only controls with multiple consumers.
PRESERVE_EXISTING_COLOURS = True  # Leave artist colours untouched.
NODE_GAP_X = 100.0  # Clear horizontal space between connected nodes.
NODE_GAP_Y = 55.0  # Clear vertical space between stacked nodes.
FRAME_PADDING = 40.0
MAX_SEARCH_SECONDS = 8.0  # Interactive search budget; keeps the best complete plan.

SUPPORTED_TREE_TYPES = {'GeometryNodeTree', 'ShaderNodeTree', 'CompositorNodeTree'}
STATELESS_SOURCES = {'GeometryNodeInputPosition', 'GeometryNodeInputIndex'}
DIRTY_DIMENSIONS = set()
_ACTIVE_SEARCH = None


def cleanup_options(overrides=None):
    options = dict(local_group_inputs=LOCALIZE_GROUP_INPUT_WIRES,
                   local_field_sources=DUPLICATE_SHARED_SOURCE_NODES,
                   remove_reroutes=CLEAR_REROUTE_NODES,
                   hide_unused_outputs=HIDE_UNUSED_GROUP_INPUT_SOCKETS,
                   match_input_colours=MATCH_GROUP_INPUT_COLOURS,
                   highlight_shared_sources=HIGHLIGHT_SHARED_SOURCES,
                   preserve_existing_colours=PRESERVE_EXISTING_COLOURS)
    for key, value in (overrides or {}).items():
        if key not in options or not isinstance(value, bool):
            raise ValueError('Unknown or invalid cleanup option: ' + str(key))
        options[key] = value
    return options


def owns_node_colour(node):
    state = node.get('nnn_colour_state')
    return bool(state and node.use_custom_color and
                max(abs(a - b) for a, b in zip(node.color, state['applied'])) < 1e-5)


def colour_controls(tree, options, warnings):
    """Colour control identities, never coincidentally equal constant values."""
    animation = tree.animation_data
    if animation and (animation.action or animation.drivers):
        warnings.append('Automatic colouring skipped in an animated or driven tree')
        return 0
    registry = tree.get('nnn_control_colours')
    registry = registry.to_dict() if registry is not None else {}
    palette = [(0.18, 0.40, 0.65), (0.55, 0.30, 0.13), (0.20, 0.48, 0.27),
               (0.50, 0.23, 0.43), (0.20, 0.48, 0.49), (0.56, 0.46, 0.15),
               (0.39, 0.29, 0.60), (0.58, 0.25, 0.25)]
    changed, seen_ids = 0, set()
    for node in tree.nodes:
        key = None
        links = [l for s in node.outputs for l in s.links if l.is_valid and not l.is_muted]
        outputs = {l.from_socket.identifier for l in links}
        if node.type == 'GROUP_INPUT' and options['match_input_colours'] and len(outputs) == 1:
            key = 'input:' + next(iter(outputs))
        elif (node.type not in {'GROUP_INPUT', 'FRAME', 'REROUTE'} and not node.inputs
              and options['highlight_shared_sources'] and len({l.to_node for l in links}) > 1):
            identity = node.get('nnn_control_id')
            if not identity or identity in seen_ids:
                identity = uuid.uuid4().hex
                node['nnn_control_id'] = identity
            seen_ids.add(identity)
            key = 'source:' + identity
        state = node.get('nnn_colour_state')
        owned = owns_node_colour(node)
        # A manual colour edit relinquishes our ownership, including when off.
        if state and not owned:
            del node['nnn_colour_state']
            state = None
        if key is None:
            if owned:
                node.color = state['original']
                node.use_custom_color = state['original_custom']
                del node['nnn_colour_state']
                changed += 1
            continue
        if options['preserve_existing_colours'] and node.use_custom_color and not owned:
            continue
        if key not in registry:
            index = len(registry)
            registry[key] = (palette[index] if index < len(palette) else
                             colorsys.hsv_to_rgb((index * 0.61803398875) % 1, 0.58, 0.55))
        colour = registry[key]
        if owned and max(abs(a - b) for a, b in zip(node.color, colour)) < 1e-5:
            continue
        original = list(state['original']) if owned else list(node.color)
        custom = bool(state['original_custom']) if owned else node.use_custom_color
        node['nnn_colour_state'] = dict(original=original, original_custom=custom, applied=list(colour))
        node.color, node.use_custom_color = colour, True
        changed += 1
    if registry:
        tree['nnn_control_colours'] = registry
    return changed


class SearchLimitReached(Exception):
    pass


class SearchBudget:
    def __init__(self, seconds):
        self.remaining = max(0.0, float(seconds))
        self.deadline = 0.0
        self.limited = False
        self.stage_limited = False

    def check(self):
        if time.perf_counter() >= self.deadline:
            self.stage_limited = True
            raise SearchLimitReached()


def check_search_budget():
    if _ACTIVE_SEARCH is not None:
        _ACTIVE_SEARCH.check()


def get_active_node_tree(context=None):
    context = context or bpy.context
    space = getattr(context, 'space_data', None)
    if not space or space.type != 'NODE_EDITOR':
        return None
    tree = getattr(space, 'edit_tree', None) or getattr(space, 'node_tree', None)
    return tree if tree and tree.bl_idname in SUPPORTED_TREE_TYPES else None


def visible_sockets(sockets):
    return [s for s in sockets if not getattr(s, 'is_unavailable', False)
            and getattr(s, 'enabled', True)
            and (not s.hide or s.is_linked)
            and s.bl_idname != 'NodeSocketVirtual']


def node_size(node):
    """Prefer the drawn bounds. Background Blender needs a conservative estimate."""
    if node.type == 'REROUTE':
        return 16.0, 16.0
    width = max(40.0, float(node.width))
    dimensions = node.dimensions
    if node.as_pointer() not in DIRTY_DIMENSIONS and dimensions.x > 1 and dimensions.y > 1:
        # UI scale multiplies both drawn dimensions; node.width is in node units.
        scale = dimensions.x / width
        if not node.hide:
            return width, float(dimensions.y / max(0.25, scale))
        ui_scale = getattr(bpy.context.preferences.system, 'ui_scale', 1.0)
        return float(dimensions.x / ui_scale), float(dimensions.y / ui_scale)
    if node.hide:
        return width, 32.0
    if node.type == 'FRAME':
        return width, max(80.0, float(node.height))
    inputs, outputs = visible_sockets(node.inputs), visible_sockets(node.outputs)
    rows = len(inputs) + len(outputs)
    controls = 2
    if node.type in {'GROUP_INPUT', 'GROUP_OUTPUT'}:
        controls = 0
    elif node.type == 'GROUP':
        controls = 1
    elif node.bl_idname in {'GeometryNodeSampleIndex', 'FunctionNodeCompare'}:
        controls = 3
    vector_rows = sum(2 for s in inputs if s.type == 'VECTOR' and not s.is_linked
                      and not getattr(s, 'hide_value', False))
    height = 36 + (rows + controls + vector_rows) * 22
    if getattr(node, 'show_preview', False):
        height += width
    return width, max(60.0, float(height))


def get_node_bounds(node):
    return node_size(node)


def socket_offsets(node, size):
    """Estimate visible socket anchors; Blender RNA exposes no drawn socket coordinates."""
    width, height = size
    result = {}
    if node.hide or node.type == 'REROUTE':
        if node.type == 'REROUTE':
            return {socket_key(s): (0.0, 0.0) for s in list(node.inputs) + list(node.outputs)}
        return {socket_key(s): (width if s.is_output else 0.0, -height / 2)
                for s in list(node.inputs) + list(node.outputs)}
    for i, socket in enumerate(visible_sockets(node.outputs)):
        result[socket_key(socket)] = (width, -min(height - 12, 34 + i * 22))
    bottom = 14.0
    for socket in reversed(visible_sockets(node.inputs)):
        rows = 3 if socket.type == 'VECTOR' and not socket.is_linked and not socket.hide_value else 1
        result[socket_key(socket)] = (0.0, -max(34.0, height - bottom - (rows - 1) * 22))
        bottom += rows * 22
    return result


def layout_connections(tree, sizes):
    anchors = {n.name: socket_offsets(n, sizes[n.name]) for n in tree.nodes}
    edges, wires = [], []
    for link in tree.links:
        # Muted/inactive links still occupy visual space. Arrange them without
        # treating them as permission to rewire or duplicate their sources.
        a, b = link.from_node.name, link.to_node.name
        start = anchors[a].get(socket_key(link.from_socket), (sizes[a][0], -sizes[a][1] / 2))
        end = anchors[b].get(socket_key(link.to_socket), (0.0, -sizes[b][1] / 2))
        edges.append((a, b))
        wires.append((a, b, (*start, *end)))
    return edges + zone_edges(tree), wires


def tree_readability(tree):
    sizes = {n.name: node_size(n) for n in tree.nodes}
    positions = {n.name: absolute_location(n) for n in tree.nodes if n.type != 'FRAME'}
    edges, wires = layout_connections(tree, sizes)
    return scope_metrics(positions, sizes, edges, wires=wires)


def frame_padding(nodes, positions, sizes):
    """Use the actual drawn margins, including titles and nested frames."""
    result = {}
    for name, node in nodes.items():
        if node.type != 'FRAME':
            continue
        members = [rect(positions[n], sizes[n]) for n in nodes if nodes[n].parent == node]
        padding = (FRAME_PADDING, FRAME_PADDING, FRAME_PADDING + 24, FRAME_PADDING)
        if members and node.dimensions.x > 1 and node.dimensions.y > 1:
            child, outer = bounds(members), rect(positions[name], sizes[name])
            measured = (child[0] - outer[0], outer[1] - child[1],
                        outer[2] - child[2], child[3] - outer[3])
            if min(measured) >= -1 and max(measured) < 4000:
                padding = tuple(max(0.0, v) for v in measured)
        result[name] = padding
    return result


def container_metrics(nodes, positions, sizes, links, wires, padding):
    ordinary = {n: p for n, p in positions.items() if nodes[n].type != 'FRAME'}
    metrics = scope_metrics(ordinary, sizes, links, wires=wires)
    boxes = {n: rect(p, sizes[n]) for n, p in ordinary.items()}
    children, ancestors = defaultdict(list), {}
    for name, node in nodes.items():
        children[node.parent.name if node.parent else None].append(name)
        ancestors[name] = set()
        parent = node.parent
        while parent:
            ancestors[name].add(parent.name)
            parent = parent.parent

    def frame_box(name):
        if name not in boxes:
            members = [frame_box(n) for n in children[name]]
            if members and nodes[name].shrink:
                b = bounds(members)
                left, right, top, bottom = padding[name]
                boxes[name] = (b[0] - left, b[1] + right, b[2] + top, b[3] - bottom)
            else:
                boxes[name] = rect(positions[name], sizes[name])
        return boxes[name]

    for name in nodes:
        frame_box(name)
    collisions = sum(1 for a, b in overlapping_pairs(boxes)
                     if (nodes[a].type == 'FRAME' or nodes[b].type == 'FRAME')
                     and a not in ancestors[b] and b not in ancestors[a])
    metrics['frame_overlaps'] = collisions
    metrics['body_overlaps'] = metrics['overlaps']
    metrics['preserve_order'] = (metrics['overlaps'] + collisions <= 2 and metrics['backwards'] <= 2
                                 and metrics['excess_gap'] <= max(1, len(ordinary)) * NODE_GAP_X * 5)
    metrics['overlaps'] += collisions
    metrics['score'] += collisions * 1000000
    return metrics


def tree_quality(tree):
    nodes = {n.name: n for n in tree.nodes}
    positions = {n: absolute_location(v) for n, v in nodes.items()}
    sizes = {n: node_size(v) for n, v in nodes.items()}
    links, wires = layout_connections(tree, sizes)
    return container_metrics(nodes, positions, sizes, links, wires, frame_padding(nodes, positions, sizes))


def capture_layout(tree):
    # Reroutes draw at a fixed size; RNA width is 140 until their first redraw.
    return {n.name: (absolute_location(n), 16.0 if n.type == 'REROUTE' else float(n.width), float(n.height),
                     bool(n.shrink) if n.type == 'FRAME' else None) for n in tree.nodes}


def restore_layout(tree, saved):
    if set(saved) != {n.name for n in tree.nodes}:
        return False
    for node in tree.nodes:
        xy, width, height, shrink = saved[node.name]
        parent = saved[node.parent.name][0] if node.parent else (0, 0)
        node.location = (xy[0] - parent[0], xy[1] - parent[1])
        if node.type == 'FRAME':
            node.shrink = shrink
            node.width, node.height = width, height
    return True


def layout_regressed(before, after):
    return (after['overlaps'] > before['overlaps'] or after['backwards'] > before['backwards']
            or after['score'] > before['score'] + max(1, abs(before['score']) * 0.001)
            or tangles_worsened(before, after))


def cleanup_regressed(before, after):
    # Removing reroutes changes the number of measured wire segments. Compare
    # the complete operation with a wider tangle tolerance than a position-only
    # proposal, but still reject lost flow, new overlaps and major obstructions.
    crowded = before['overlaps'] >= max(3, before.get('node_count', 0) * 0.20)
    severe_tangle = (after['crossings'] - before['crossings'] > max(12, before['crossings'] * 0.25)
                     and after['wire_node_hits'] - before['wire_node_hits'] > max(4, before['wire_node_hits'] * 0.35))
    return (after['overlaps'] > before['overlaps'] or after['backwards'] > before['backwards']
            or after['score'] > before['score'] + max(1, abs(before['score']) * 0.001)
            or (not crowded and (severe_tangle or after['wire_length'] > before['wire_length'] * 2)))


def capture_cleanup(tree):
    """Checkpoint only the topology and presentation that cleanup can change."""
    def address(socket):
        sockets = socket.node.outputs if socket.is_output else socket.node.inputs
        return socket.node.name, list(sockets).index(socket)

    reroutes, presentation, connections = {}, {}, {}
    for node in tree.nodes:
        presentation[node.name] = (node.hide, [s.hide for s in node.inputs], [s.hide for s in node.outputs])
        if node.type == 'REROUTE':
            properties = {}
            for prop in node.bl_rna.properties:
                if (prop.is_readonly or prop.type in {'POINTER', 'COLLECTION'}
                        or prop.identifier.startswith('bl_')
                        or prop.identifier in {'width', 'height', 'location_absolute'}):
                    continue
                value = getattr(node, prop.identifier)
                properties[prop.identifier] = tuple(value) if getattr(prop, 'is_array', False) else value
            reroutes[node.name] = (properties, node.parent.name if node.parent else None,
                                   node.id_properties_ensure().to_dict())
        for socket in node.inputs:
            if socket.is_linked:
                connections[address(socket)] = [(address(l.from_socket), l.is_muted) for l in ordered_links(socket)]
    return dict(layout=capture_layout(tree), reroutes=reroutes, presentation=presentation,
                connections=connections, active=tree.nodes.active.name if tree.nodes.active else None)


def restore_cleanup(tree, saved):
    # Leave existing functional nodes and their identities intact. Recreate only
    # deleted reroutes; unchanged/custom connections are never rebuilt.
    for node in list(tree.nodes):
        if node.name not in saved['layout']:
            tree.nodes.remove(node)
    for name, (properties, parent, custom) in saved['reroutes'].items():
        if name in tree.nodes:
            continue
        node = tree.nodes.new('NodeReroute')
        for key, value in properties.items():
            setattr(node, key, value)
        node.parent = tree.nodes.get(parent) if parent else None
        for key, value in custom.items():
            node[key] = value
    for node in tree.nodes:
        for index, socket in enumerate(node.inputs):
            entries = saved['connections'].get((node.name, index), [])
            desired = [(tree.nodes[name].outputs[i], muted) for (name, i), muted in entries]
            current = [(l.from_socket, l.is_muted) for l in ordered_links(socket)]
            if current != desired and not replace_socket_links(tree, socket, desired, require_valid=False):
                raise RuntimeError('Could not restore a cleanup checkpoint; use Undo')
        hidden, inputs, outputs = saved['presentation'][node.name]
        node.hide = hidden
        for sockets, states in ((node.inputs, inputs), (node.outputs, outputs)):
            for socket, state in zip(sockets, states):
                socket.hide = state
    restore_layout(tree, saved['layout'])
    tree.nodes.active = tree.nodes.get(saved['active']) if saved['active'] else None
    DIRTY_DIMENSIONS.clear()


def absolute_location(node):
    x, y = map(float, node.location)
    parent = node.parent
    while parent:
        x += parent.location.x
        y += parent.location.y
        parent = parent.parent
    return x, y


def set_absolute_location(node, xy):
    px, py = absolute_location(node.parent) if node.parent else (0.0, 0.0)
    node.location = (xy[0] - px, xy[1] - py)


def socket_key(socket):
    return (socket.node.name, bool(socket.is_output), socket.identifier)


def terminal_source(socket):
    seen = set()
    while socket.node.type == 'REROUTE':
        node = socket.node
        if node in seen or len(node.inputs[0].links) != 1:
            return None
        seen.add(node)
        link = node.inputs[0].links[0]
        if link.is_muted or not link.is_valid:
            return None
        socket = link.from_socket
    return socket


def ordered_links(socket):
    links = list(socket.links)
    if socket.is_multi_input:
        links.sort(key=lambda link: link.multi_input_sort_id, reverse=True)
    return links


def safe_reroute_conversion(source, target):
    """A bypass must not remove an intermediate type conversion."""
    sequence, seen = [target.type], set()
    while True:
        if not source.bl_idname.startswith('NodeSocket') or source.bl_idname == 'NodeSocketVirtual':
            return False
        sequence.append(source.type)
        if source.node.type != 'REROUTE':
            break
        if source.node in seen or len(source.node.inputs[0].links) != 1:
            return False
        seen.add(source.node)
        source = source.node.inputs[0].links[0].from_socket
    compressed = [v for i, v in enumerate(sequence) if i == 0 or v != sequence[i - 1]]
    return len(compressed) <= 2


def replace_socket_links(tree, socket, replacements, require_valid=True):
    """Replace one complete input list atomically, including ordered multi-inputs."""
    previous = [(link.from_socket, link.is_muted) for link in ordered_links(socket)]
    target_node, target_index = socket.node, list(socket.node.inputs).index(socket)

    def install(entries):
        target = target_node.inputs[target_index]
        addresses = [(source.node.name, list(source.node.outputs).index(source), muted) for source, muted in entries]
        for link in list(target.links):
            tree.links.remove(link)
        links = []
        for name, index, muted in addresses:
            # Reroute type inference can replace RNA sockets while linking.
            source = tree.nodes[name].outputs[index]
            target = target_node.inputs[target_index]
            link = tree.links.new(source, target, verify_limits=True)
            if link is None:
                raise RuntimeError('Blender rejected a replacement connection')
            link.is_muted = muted
            links.append(link)
        target = target_node.inputs[target_index]
        if len(target.links) != len(entries):
            raise RuntimeError(f'Blender changed the connection count at {target.node.name}: {target.name} '
                               f'({len(target.links)} instead of {len(entries)})')
        if target.is_multi_input:
            for index, desired in enumerate(links):
                current = ordered_links(target)[index]
                if current != desired:
                    desired.swap_multi_input_sort_id(current)
        tree.update_tag()
        # Do not evaluate the user's scene for each rewire. If validation is not
        # ready or fails, retain the original path conservatively.
        # During rollback, reroutes may not have their upstream connection yet.
        # Restore their original paths before asking Blender to infer socket types.
        return not require_valid or all(link.is_valid for link in links)

    try:
        if install(replacements):
            return True
    except Exception:
        if not require_valid:
            raise
        pass
    install(previous)
    return False


def protected_reroute(node):
    return (node.label or node.use_custom_color or node.mute or node.keys()
            or not node.inputs[0].is_linked or not node.outputs[0].is_linked)


def flatten_reroutes(tree, warnings):
    """Only remove a reroute component after every terminal connection succeeds."""
    remaining = {n for n in tree.nodes if n.type == 'REROUTE'}
    removed = 0
    while remaining:
        root = min(remaining, key=lambda n: n.name)
        component, queue = set(), [root]
        while queue:
            node = queue.pop()
            if node in component:
                continue
            component.add(node)
            for socket in list(node.inputs) + list(node.outputs):
                for link in socket.links:
                    for other in (link.from_node, link.to_node):
                        if other.type == 'REROUTE' and other not in component:
                            queue.append(other)
        remaining -= component
        # Keep the entire branch when even one endpoint is unfinished or annotated.
        if any(protected_reroute(n) for n in component):
            continue
        targets = {link.to_socket for n in component for s in n.outputs for link in s.links
                   if link.to_node not in component}
        plan, safe = [], True
        for target in targets:
            old = [(l.from_socket, l.is_muted) for l in ordered_links(target)]
            new = []
            for source, muted in old:
                if source.node in component and not safe_reroute_conversion(source, target):
                    safe = False
                    break
                resolved = terminal_source(source) if source.node in component else source
                if resolved is None or resolved.bl_idname == 'NodeSocketVirtual' or target.bl_idname == 'NodeSocketVirtual':
                    safe = False
                    break
                new.append((resolved, muted))
            # Duplicate occurrences carry meaning for Join Geometry. Keep their paths.
            if len({socket_key(s) for s, _ in new}) != len(new):
                safe = False
            plan.append((target, old, new))
        if not safe or any(l.is_muted or not l.is_valid for n in component
                           for s in n.inputs for l in s.links):
            warnings.append('Kept a reroute path with ambiguous or unsupported connections')
            continue
        applied = []
        for target, old, new in plan:
            if not replace_socket_links(tree, target, new):
                safe = False
                break
            applied.append((target, old))
        if not safe:
            for target, old in applied:
                replace_socket_links(tree, target, old)
            warnings.append('Kept a reroute path that Blender could not reconnect')
            continue
        for node in component:
            tree.nodes.remove(node)
            removed += 1
    return removed


def prefer_intact_layout(intact, modified):
    """Compare completed plans, not just how far each improved over the mess."""
    if intact['overlaps'] > modified['overlaps'] or intact['backwards'] > modified['backwards']:
        return False
    if intact['overlaps'] < modified['overlaps']:
        return True
    if intact['backwards'] < modified['backwards']:
        return (intact['wire_node_hits'] <= modified['wire_node_hits'] + 2
                and intact['crossings'] <= modified['crossings'] + 4)
    return (intact['score'] < modified['score'] * 0.975
            and intact['wire_node_hits'] <= modified['wire_node_hits']
            and intact['crossings'] <= modified['crossings'] + 2)


def localize_sources(tree, warnings, options=None):
    options = cleanup_options(options)
    created = 0
    animation = tree.animation_data
    if animation and animation.action:
        warnings.append('Source splitting skipped in an animated tree')
        return created
    driven_paths = [d.data_path for d in animation.drivers] if animation else []
    for source in list(tree.nodes):
        is_group_input = source.type == 'GROUP_INPUT' and options['local_group_inputs']
        is_field = source.bl_idname in STATELESS_SOURCES and options['local_field_sources']
        if not (is_group_input or is_field):
            continue
        if source.mute or any(path.startswith(source.path_from_id()) for path in driven_paths):
            continue
        targets = defaultdict(list)
        for socket in source.outputs:
            for link in socket.links:
                if link.to_node.type != 'REROUTE' and link.is_valid and not link.is_muted:
                    targets[link.to_node].append(link)
        if len(targets) < 2:
            continue
        xs = [absolute_location(n)[0] for n in targets]
        ys = [absolute_location(n)[1] for n in targets]
        distant = max(xs) - min(xs) > 700 or max(ys) - min(ys) > 500
        distant |= any(n.parent != source.parent for n in targets)
        distant |= max(xs) - absolute_location(source)[0] > 900
        if not distant:
            continue
        keep = min(targets, key=lambda n: (math.dist(absolute_location(source), absolute_location(n)), n.name))
        for target in sorted(targets, key=lambda n: n.name):
            if target == keep:
                continue
            duplicate = tree.nodes.new(source.bl_idname)
            duplicate.select = False
            duplicate.parent = target.parent
            duplicate.width = source.width
            duplicate.label = source.label
            duplicate.use_custom_color = source.use_custom_color
            duplicate.color = source.color
            if owns_node_colour(source):
                duplicate['nnn_colour_state'] = source['nnn_colour_state'].to_dict()
            duplicate.hide = False
            duplicate['nnn_source_origin'] = source.get('nnn_source_origin', source.name)
            duplicate['nnn_local_source'] = True
            destination = absolute_location(target)
            set_absolute_location(duplicate, (destination[0] - duplicate.width - NODE_GAP_X, destination[1]))
            mapping = {s.identifier: s for s in duplicate.outputs}
            affected, valid = [], True
            for socket in {l.to_socket for l in targets[target]}:
                old = [(l.from_socket, l.is_muted) for l in ordered_links(socket)]
                new = [(mapping.get(s.identifier, s) if s.node == source else s, muted) for s, muted in old]
                if not replace_socket_links(tree, socket, new):
                    valid = False
                    break
                affected.append((socket, old))
            if not valid:
                for socket, old in affected:
                    replace_socket_links(tree, socket, old)
                tree.nodes.remove(duplicate)
                warnings.append('Skipped a source that could not be copied safely')
                continue
            if is_group_input and options['hide_unused_outputs']:
                for socket in duplicate.outputs:
                    socket.hide = not socket.is_linked
            elif is_group_input:
                for old, socket in zip(source.outputs, duplicate.outputs):
                    socket.hide = old.hide and not socket.is_linked
            # A later search may be cancelled or reject every candidate. The
            # new source must already have a clear place beside its consumer.
            place_new_source(tree, duplicate, destination)
            created += 1
    return created


def place_new_source(tree, node, destination):
    size = node_size(node)
    x = destination[0] - size[0] - NODE_GAP_X
    obstacles = [rect(absolute_location(other), node_size(other)) for other in tree.nodes
                 if other != node and other.type != 'FRAME']
    candidates = {destination[1]}
    for box in obstacles:
        if min(x + size[0], box[1]) > max(x, box[0]) - NODE_GAP_Y:
            candidates.update((box[2] + size[1] + NODE_GAP_Y, box[3] - NODE_GAP_Y))
    for y in sorted(candidates, key=lambda y: (abs(y - destination[1]), -y)):
        if not any(overlaps(rect((x, y), size), box, NODE_GAP_Y - 1) for box in obstacles):
            set_absolute_location(node, (x, y))
            return


def tidy_group_inputs(tree, options=None):
    changed = 0
    if not cleanup_options(options)['hide_unused_outputs']:
        return changed
    for node in tree.nodes:
        if node.type != 'GROUP_INPUT' or not any(s.is_linked for s in node.outputs):
            continue
        dirty = node.hide
        node.hide = False
        for socket in node.outputs:
            hide = not socket.is_linked
            dirty |= socket.hide != hide
            socket.hide = hide
        if dirty:
            DIRTY_DIMENSIONS.add(node.as_pointer())
            changed += 1
    return changed


def bounds(rects):
    if not rects:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(r[0] for r in rects), max(r[1] for r in rects),
            max(r[2] for r in rects), min(r[3] for r in rects))


def rect(position, size):
    x, y = position
    return x, x + size[0], y, y - size[1]


def overlaps(a, b, padding=0.0):
    return (min(a[1], b[1]) - max(a[0], b[0]) > -padding
            and min(a[2], b[2]) - max(a[3], b[3]) > -padding)


def overlapping_pairs(boxes):
    """Sweep from left to right, retaining the same one-unit tolerance."""
    ordered = sorted(boxes, key=lambda n: boxes[n][0])
    for i, a in enumerate(ordered):
        first = boxes[a]
        for j in range(i + 1, len(ordered)):
            b = ordered[j]
            second = boxes[b]
            if second[0] >= first[1] - 1:
                break
            if overlaps(first, second, -1.0):
                yield a, b


def crossing(a, b, c, d, include_touch=False):
    def cross(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    values = (cross(a, b, c), cross(a, b, d), cross(c, d, a), cross(c, d, b))
    if include_touch:
        return (values[0] * values[1] <= 0 and values[2] * values[3] <= 0
                and any(abs(v) > 1e-9 for v in values))
    return values[0] * values[1] < 0 and values[2] * values[3] < 0


def tangles_worsened(before, after):
    crowded = before['overlaps'] >= max(3, before.get('node_count', 0) * 0.20)
    # A densely piled input needs room to unfold. Otherwise do not exchange a
    # large new tangle for a small win in a different weighted metric.
    if not crowded:
        cross_growth = after['crossings'] - before['crossings']
        hit_growth = after.get('wire_node_hits', 0) - before.get('wire_node_hits', 0)
        if before.get('preserve_order', False):
            if cross_growth > max(3, before['crossings'] * 0.08):
                return True
            if hit_growth > max(1, before.get('wire_node_hits', 0) * 0.05):
                return True
            if (after['overlaps'] >= before['overlaps']
                    and after.get('backwards', 0) >= before.get('backwards', 0)
                    and after.get('height', 0) > before.get('height', float('inf')) * 1.05):
                return True
        if (cross_growth > max(6, before['crossings'] * 0.25)
                and after.get('wire_node_hits', 0) >= before.get('wire_node_hits', 0) * 0.9
                and after['wire_length'] >= before['wire_length'] * 0.95):
            return True
        if (hit_growth > max(1, before.get('wire_node_hits', 0) * 0.15)
                and after['crossings'] >= before['crossings'] * 0.95):
            return True
    # Unfolding a vertical/backwards chain needs horizontal room. Permit that
    # room only when crossings and node obstructions do not increase.
    forward_repair = (after.get('backwards', 0) < before.get('backwards', 0)
                      and after['overlaps'] <= before['overlaps']
                      and after['crossings'] <= before['crossings']
                      and after.get('wire_node_hits', 0) <= before.get('wire_node_hits', 0))
    length_limit = 1.75 if forward_repair else 1.20
    length_exploded = (after['wire_length'] > before['wire_length'] * length_limit
                       and not crowded)
    return length_exploded or (after['wire_length'] > before['wire_length'] * 1.1
            and after['crossings'] > before['crossings'] + max(3, before['crossings'] * 0.2))


def segment_hits_rect(p, q, box):
    """Clip a segment to the interior of a node body (Liang-Barsky)."""
    lo, hi = 0.0, 1.0
    for origin, delta, lower, upper in ((p[0], q[0] - p[0], box[0], box[1]),
                                       (p[1], q[1] - p[1], box[3], box[2])):
        if abs(delta) < 1e-9:
            if origin <= lower or origin >= upper:
                return False
        else:
            aa, bb = (lower - origin) / delta, (upper - origin) / delta
            lo, hi = max(lo, min(aa, bb)), min(hi, max(aa, bb))
            if lo >= hi:
                return False
    return True


def wire_points(start, end):
    # A rendering proxy, not Blender's private draw code. Horizontal tangents
    # approximate ordinary node noodles better than a single diagonal chord.
    handle = abs(end[0] - start[0]) * 0.5
    points = []
    for i in range(13):
        t, u = i / 12, 1 - i / 12
        x = u**3 * start[0] + 3*u*u*t*(start[0] + handle) + 3*u*t*t*(end[0] - handle) + t**3*end[0]
        y = (u**3 + 3*u*u*t)*start[1] + (3*u*t*t + t**3)*end[1]
        points.append((x, y))
    return points


def prepared_segments(points):
    return sorted((min(p[0], q[0]), max(p[0], q[0]), min(p[1], q[1]), max(p[1], q[1]), p, q)
                  for p, q in zip(points, points[1:]))


def curves_cross(first, second):
    return segments_cross(prepared_segments(first), prepared_segments(second))


def segments_cross(a_segments, b_segments):
    """Both lists are sorted by left extent, even for backwards noodles."""
    start = 0
    for left, right, low, high, p, q in a_segments:
        while start < len(b_segments) and b_segments[start][1] < left:
            start += 1
        for x0, x1, y0, y1, r, s in b_segments[start:]:
            if x0 > right:
                break
            if x1 >= left and y1 >= low and high >= y0:
                if crossing(p, q, r, s, include_touch=True):
                    return True
    return False


def scope_metrics(positions, sizes, edges, ports=None, wires=None):
    check_search_budget()
    names = sorted(positions)
    rectangles = {n: rect(positions[n], sizes[n]) for n in names}
    collisions = sum(1 for _ in overlapping_pairs(rectangles))
    backwards, length, excess, segments = 0, 0.0, 0.0, []
    wire_specs = wires if wires is not None else [(a, b, (ports or {}).get(
        (a, b), (sizes[a][0], -sizes[a][1] / 2, 0, -sizes[b][1] / 2))) for a, b in edges]
    for a, b, offsets in wire_specs:
        if a == b:
            continue
        sx, sy = positions[a][0] + offsets[0], positions[a][1] + offsets[1]
        tx, ty = positions[b][0] + offsets[2], positions[b][1] + offsets[3]
        gap = tx - sx
        backwards += gap < -12
        length += math.hypot(gap, ty - sy)
        excess += max(0.0, gap - NODE_GAP_X * 3)
        segments.append((a, b, (sx, sy), (tx, ty)))
    crossings, wire_node_hits = 0, 0
    curves, counts = {}, defaultdict(int)
    for _, _, p, q in segments:
        counts[p, q] += 1
        if (p, q) not in curves:
            points = wire_points(p, q)
            curves[p, q] = (prepared_segments(points), (min(v[0] for v in points), max(v[0] for v in points),
                                    min(v[1] for v in points), max(v[1] for v in points)))
    ordered = sorted(curves, key=lambda key: curves[key][1][0])
    for i, (p, q) in enumerate(ordered):
        if i % 16 == 0:
            check_search_budget()
        curve, envelope = curves[p, q]
        for r, s in ordered[i + 1:]:
            other, box = curves[r, s]
            if box[0] > envelope[1]:
                break
            if p == r or p == s or q == r or q == s:
                continue
            if envelope[2] <= box[3] and box[2] <= envelope[3] and segments_cross(curve, other):
                crossings += counts[p, q] * counts[r, s]
    obstacles = sorted(((box[0] + 6, box[1] - 6, box[2] - 6, box[3] + 6), name)
                       for name, box in rectangles.items() if min(sizes[name]) >= 25)
    for a, b, p, q in segments:
        curve, envelope = curves[p, q]
        for inset, name in obstacles:
            if envelope[1] <= inset[0]:
                break
            if (envelope[0] >= inset[1] or envelope[3] < inset[3] or envelope[2] > inset[2]
                    or name == a or name == b):
                continue
            wire_node_hits += any(segment_hits_rect(c, d, inset) for x0, x1, y0, y1, c, d in curve
                                  if x1 >= inset[0] and x0 <= inset[1] and y1 >= inset[3] and y0 <= inset[2])
    box = bounds(list(rectangles.values()))
    width, height = box[1] - box[0], box[2] - box[3]
    score = collisions * 1000000 + backwards * 200000 + crossings * 250 + wire_node_hits * 3000
    score += length + excess * 1.5 + width * 2 + height * 0.5
    return dict(node_count=len(names), overlaps=collisions, backwards=backwards, crossings=crossings, wire_node_hits=wire_node_hits,
                wire_length=round(length, 2), excess_gap=round(excess, 2),
                width=round(width, 2), height=round(height, 2), score=score)


def strongly_connected(names, edges):
    """Iterative Kosaraju traversal; large graphs need no Python recursion limit."""
    outgoing, incoming = {n: [] for n in names}, {n: [] for n in names}
    for a, b in sorted(set(edges)):
        if a in outgoing and b in outgoing:
            outgoing[a].append(b)
            incoming[b].append(a)
    visited, finished = set(), []
    for root in sorted(names):
        if root in visited:
            continue
        visited.add(root)
        stack = [(root, iter(outgoing[root]))]
        while stack:
            node, iterator = stack[-1]
            child = next(iterator, None)
            if child is None:
                finished.append(node)
                stack.pop()
            elif child not in visited:
                visited.add(child)
                stack.append((child, iter(outgoing[child])))
    visited, components = set(), []
    for root in reversed(finished):
        if root in visited:
            continue
        members, queue = set(), [root]
        visited.add(root)
        while queue:
            node = queue.pop()
            members.add(node)
            for parent in incoming[node]:
                if parent not in visited:
                    visited.add(parent)
                    queue.append(parent)
        components.append(members)
    return components


def dag_order(names, edges, original):
    """Break layout feedback only inside source cycles; keep all Blender links."""
    children = {n: set() for n in names}
    parents = {n: set() for n in names}
    for a, b in edges:
        if a != b:
            children[a].add(b)
            parents[b].add(a)
    remaining = set(names)
    order, feedback = [], set()
    while remaining:
        ready = [n for n in remaining if not (parents[n] & remaining)]
        if not ready:
            components = strongly_connected(remaining, edges)
            sources = [part for part in components
                       if not any((parents[n] & remaining) - part for n in part)]
            candidates = set().union(*sources)
            choice = min(candidates, key=lambda n: (len(parents[n] & remaining), original[n][0], n))
            feedback.update((p, choice) for p in parents[choice] & remaining)
            ready = [choice]
        ready.sort(key=lambda n: (-original[n][1], original[n][0], n))
        for n in ready:
            order.append(n)
            remaining.remove(n)
    forward = [(a, b) for a, b in edges if (a, b) not in feedback]
    return order, forward, feedback


def settle_y(positions, sizes, order, clearance=NODE_GAP_Y, only_overlaps=False):
    """Move down only far enough to clear nodes occupying the same x interval."""
    placed = []
    for name in order:
        x, desired = positions[name]
        y = desired
        for _ in range(len(placed) + 1):
            r = rect((x, y), sizes[name])
            hits = [rect(positions[p], sizes[p]) for p in placed
                    if overlaps(r, rect(positions[p], sizes[p]), 0 if only_overlaps else clearance)]
            hits = [h for h in hits if min(r[1], h[1]) > max(r[0], h[0]) - 12]
            if not hits:
                break
            y = min(h[3] - clearance for h in hits)
        positions[name] = (x, y)
        placed.append(name)


def balanced_column(names, desired, sizes):
    """Least-squares spacing for a fixed order, using pooled adjacent violators."""
    offsets, offset, pools = {}, 0.0, []
    for index, name in enumerate(names):
        offsets[name] = offset
        pools.append([index, index + 1, desired[name] + offset, 1])
        while len(pools) > 1 and pools[-2][2] / pools[-2][3] < pools[-1][2] / pools[-1][3]:
            right, left = pools.pop(), pools.pop()
            pools.append([left[0], right[1], left[2] + right[2], left[3] + right[3]])
        offset += sizes[name][1] + NODE_GAP_Y
    result = {}
    for start, end, total, count in pools:
        for name in names[start:end]:
            result[name] = total / count - offsets[name]
    return result


def tighten_horizontal(positions, sizes, order, parents, children, ports):
    """Use spare x space without crossing neighbours or reversing connections."""
    result = dict(positions)
    left_edge = min(p[0] for p in positions.values())
    for name in list(reversed(order)) + list(order):
        if not children[name] and not parents[name]:
            continue
        x, y = result[name]
        desired = [result[p][0] + ports[p, name][0] - ports[p, name][2] + NODE_GAP_X for p in parents[name]]
        desired += [result[c][0] + ports[name, c][2] - ports[name, c][0] - NODE_GAP_X for c in children[name]]
        lower = max([left_edge] + [result[p][0] + ports[p, name][0] - ports[p, name][2] + NODE_GAP_X for p in parents[name]])
        upper = min([float('inf')] + [result[c][0] + ports[name, c][2] - ports[name, c][0] - NODE_GAP_X for c in children[name]])
        own = rect((x, y), sizes[name])
        for other, xy in result.items():
            if other == name:
                continue
            box = rect(xy, sizes[other])
            if min(box[2], own[2]) > max(box[3], own[3]) - NODE_GAP_Y:
                if box[0] >= own[1]:
                    upper = min(upper, box[0] - sizes[name][0] - NODE_GAP_X)
                elif box[1] <= own[0]:
                    lower = max(lower, box[1] + NODE_GAP_X)
        if lower <= upper:
            result[name] = (max(lower, min(upper, statistics.median_low(desired))), y)
    return result


def long_edge_candidates(original, sizes, forward, ports, rank, column_x):
    """Order long links through temporary solver vertices, never Blender nodes."""
    if not any(rank[b] - rank[a] > 1 for a, b in forward):
        return []
    if sum(max(0, rank[b] - rank[a] - 1) for a, b in forward) > 2000:
        return []
    positions = {n: (column_x[rank[n]], xy[1]) for n, xy in original.items()}
    work_sizes, levels = dict(sizes), defaultdict(list)
    incoming, outgoing = defaultdict(list), defaultdict(list)
    tie_order = {n: i for i, n in enumerate(sorted(original))}
    for name in original:
        levels[rank[name]].append(name)
    for index, (a, b) in enumerate(forward):
        offset = ports[a, b]
        previous, start = a, offset[:2]
        for level in range(rank[a] + 1, rank[b]):
            name = ('wire', index, level)
            t = (level - rank[a]) / (rank[b] - rank[a])
            y = (1 - t) * (original[a][1] + offset[1]) + t * (original[b][1] + offset[3]) + 8
            x = column_x.get(level, (1 - t) * positions[a][0] + t * positions[b][0])
            positions[name], work_sizes[name] = (x, y), (16, 16)
            tie_order[name] = len(tie_order)
            levels[level].append(name)
            outgoing[previous].append((name, start[1], -8))
            incoming[name].append((previous, start[1], -8))
            previous, start = name, (0, -8)
        outgoing[previous].append((b, start[1], offset[3]))
        incoming[b].append((previous, start[1], offset[3]))
    candidates = []
    for sweep in range(4):
        reverse = sweep % 2 == 1
        for level in sorted(levels, reverse=reverse):
            desired = {}
            for n in levels[level]:
                adjacent = outgoing[n] if reverse else incoming[n]
                desired[n] = statistics.median(
                    [positions[p][1] + end - start if reverse else positions[p][1] + start - end
                     for p, start, end in adjacent]) if adjacent else positions[n][1]
            levels[level].sort(key=lambda n: (-desired[n] + work_sizes[n][1] / 2, tie_order[n]))
            placed = balanced_column(levels[level], desired, work_sizes)
            for n in levels[level]:
                positions[n] = (positions[n][0], placed[n])
        candidates.append((f'long-edge order {sweep}', {n: positions[n] for n in original}))
    return candidates


def refine_vertical_order(positions, sizes, edges, ports, wires):
    """Try a bounded set of neighbouring swaps; accept only measured improvements."""
    if len(positions) > 120:
        return positions
    best = dict(positions)
    baseline = scope_metrics(best, sizes, edges, ports, wires)
    if not baseline['crossings']:
        return best
    for iteration in range(16):
        columns = defaultdict(list)
        for name in best:
            columns[round(best[name][0], 1)].append(name)
        attempts, changed = 0, False
        for column in sorted(columns):
            names = sorted(columns[column], key=lambda n: (-best[n][1], n))
            for upper, lower in zip(names, names[1:]):
                if attempts >= 16:
                    break
                attempts += 1
                trial = dict(best)
                top = best[upper][1]
                gap = max(NODE_GAP_Y, top - sizes[upper][1] - best[lower][1])
                trial[lower] = (best[lower][0], top)
                trial[upper] = (best[upper][0], top - sizes[lower][1] - gap)
                report = scope_metrics(trial, sizes, edges, ports, wires)
                movement = math.dist(best[upper], trial[upper]) + math.dist(best[lower], trial[lower])
                if (report['score'] + movement * 0.12 < baseline['score']
                        and report['overlaps'] <= baseline['overlaps']
                        and report['backwards'] <= baseline['backwards']
                        and not tangles_worsened(baseline, report)):
                    best, baseline, changed = trial, report, True
                    break
            if changed:
                break
        if not changed:
            break
    return best


def place_private_controls(positions, sizes, children, ports, private_sources):
    result, groups = dict(positions), defaultdict(list)
    for name in private_sources:
        if len(children[name]) == 1:
            groups[children[name][0]].append(name)
    for target in sorted(groups):
        names = sorted(groups[target], key=lambda n: (-ports[n, target][3], n))
        desired = {n: result[target][1] + ports[n, target][3] - ports[n, target][1] for n in names}
        ys = balanced_column(names, desired, sizes)
        local = {n: (result[target][0] + ports[n, target][2] - ports[n, target][0] - NODE_GAP_X, ys[n]) for n in names}
        obstacles = [rect(xy, sizes[n]) for n, xy in result.items() if n not in names]
        shifts = {0.0}
        for n, xy in local.items():
            box = rect(xy, sizes[n])
            for other in obstacles:
                if min(box[1], other[1]) > max(box[0], other[0]) - NODE_GAP_Y:
                    shifts.add(other[2] + NODE_GAP_Y - box[3])
                    shifts.add(other[3] - NODE_GAP_Y - box[2])
        for shift in sorted(shifts, key=lambda v: (abs(v), -v)):
            trial = {n: (xy[0], xy[1] + shift) for n, xy in local.items()}
            if not any(overlaps(rect(xy, sizes[n]), obstacle, NODE_GAP_Y - 0.01)
                       for n, xy in trial.items() for obstacle in obstacles):
                result.update(trial)
                break
    return result


def place_shared_controls(positions, sizes, edges, ports, wires, sources):
    result = dict(positions)
    for name in sorted(sources)[:8]:
        targets = sorted({b for a, b in edges if a == name})
        if len(targets) < 2:
            continue
        x = min(result[t][0] + ports[name, t][2] - ports[name, t][0] - NODE_GAP_X for t in targets)
        anchors = [result[t][1] + ports[name, t][3] - ports[name, t][1] for t in targets]
        desired = statistics.median(anchors)
        ys = {desired, result[name][1], min(anchors), max(anchors)}
        body = rect((x, desired), sizes[name])
        for other, xy in result.items():
            if other != name:
                obstacle = rect(xy, sizes[other])
                if min(body[1], obstacle[1]) > max(body[0], obstacle[0]) - NODE_GAP_Y:
                    ys.update((obstacle[2] + NODE_GAP_Y + sizes[name][1], obstacle[3] - NODE_GAP_Y))
        baseline = scope_metrics(result, sizes, edges, ports, wires)
        best, cost = result, baseline['score']
        for y in sorted(ys, key=lambda v: (abs(v - desired), v))[:6]:
            trial = dict(result, **{name: (x, y)})
            if any(overlaps(rect((x, y), sizes[name]), rect(p, sizes[n]), NODE_GAP_Y - 0.01)
                   for n, p in result.items() if n != name):
                continue
            report = scope_metrics(trial, sizes, edges, ports, wires)
            score = report['score'] + math.dist(result[name], (x, y)) * 0.12
            if (score < cost * 0.995 and report['backwards'] <= baseline['backwards']
                    and report['overlaps'] <= baseline['overlaps'] and not tangles_worsened(baseline, report)):
                best, cost = trial, score
        result = best
    return result


def chain_runs(names, edges):
    """Only straighten unambiguous runs. Parallel inputs keep their stack."""
    incoming, outgoing = defaultdict(set), defaultdict(set)
    for a, b in edges:
        if a != b:
            incoming[b].add(a)
            outgoing[a].add(b)
    following = {a: b for a, b in edges if a != b and len(outgoing[a]) == len(incoming[b]) == 1}
    for start in sorted(set(following) - set(following.values())):
        run = [start]
        while run[-1] in following:
            run.append(following[run[-1]])
        if len(run) >= 3 and all(n in names for n in run):
            yield run


def straighten_runs(points, sizes, runs):
    result = dict(points)
    for run in runs:
        center = statistics.median(points[n][1] - sizes[n][1] / 2 for n in run)
        trial = {n: (points[n][0], center + sizes[n][1] / 2) for n in run}
        if any(overlaps(rect(xy, sizes[n]), rect(other, sizes[m]), 28)
               for n, xy in trial.items() for m, other in result.items() if m not in trial):
            continue
        result.update(trial)
    return result


def chain_cost(points, sizes, runs):
    # Reward a level path over a marginally narrower but stair-stepped layout.
    return sum(min(300, abs((points[a][1] - sizes[a][1] / 2) - (points[b][1] - sizes[b][1] / 2)))
               for run in runs for a, b in zip(run, run[1:]))


def solve_scope(original, sizes, edges, force=False, ports=None, wires=None, alignment='sockets', private_sources=(), shared_sources=()):
    if len(original) < 2:
        return original, 'unchanged'
    names = sorted(original)
    edges = sorted(set(edges))
    order, forward, feedback = dag_order(names, edges, original)
    order_index = {name: index for index, name in enumerate(order)}
    parents, children = defaultdict(list), defaultdict(list)
    for a, b in forward:
        parents[b].append(a)
        children[a].append(b)
    candidates = [('original', dict(original))]
    ports = ports or {(a, b): (sizes[a][0], -sizes[a][1] / 2, 0, -sizes[b][1] / 2) for a, b in edges}

    if alignment == 'branches':
        # Solve damaged islands in place. Prefer their neighbours' original
        # positions, including branches with an intentional parallel stack.
        result = dict(original)
        for branch in connected_branches(names, edges):
            if len(branch) < 2:
                continue
            local = {n: original[n] for n in sorted(branch)}
            links = [(a, b) for a, b in edges if a in branch]
            paths = [w for w in wires if w[0] in branch] if wires is not None else None
            quality = scope_metrics(local, sizes, links, ports, paths)
            if (not quality['overlaps'] and not quality['backwards']
                    and quality['excess_gap'] <= len(branch) * NODE_GAP_X * 2):
                continue
            proposed, _ = solve_scope(local, sizes, links, force, ports, paths, 'sockets',
                                      [n for n in private_sources if n in branch],
                                      [n for n in shared_sources if n in branch])
            result.update(proposed)
        return result, 'independent branches'

    def relative_y(a, b, level_chain=False):
        offset = ports[a, b]
        if ((alignment == 'centres' or level_chain or (len(children[a]) == 1 and len(parents[b]) == 1))
                and abs(offset[0] - sizes[a][0]) < 1 and abs(offset[2]) < 1):
            return (sizes[a][1] - sizes[b][1]) / 2
        return offset[3] - offset[1]
    repair = dict(original)
    settle_y(repair, sizes, sorted(names, key=lambda n: (-original[n][1], n)),
             clearance=28 if alignment == 'repair' else NODE_GAP_Y, only_overlaps=alignment == 'repair')
    candidates.append(('spacing repair', repair))
    if alignment == 'repair':
        before = scope_metrics(original, sizes, edges, ports, wires)
        after = scope_metrics(repair, sizes, edges, ports, wires)
        movement = sum(math.dist(original[n], repair[n]) for n in names)
        if (after['score'] + movement * 0.12 < before['score']
                and after['overlaps'] <= before['overlaps'] and after['backwards'] <= before['backwards']
                and not tangles_worsened(before, after)):
            return repair, 'local overlap repair'
        return original, 'original'

    # Remove empty horizontal bands without changing the established vertical order.
    compact = dict(original)
    base_x = min(p[0] for p in original.values())
    spatial_predecessors = defaultdict(list)
    x_order = sorted(names, key=lambda n: (original[n][0], n))
    for i, name in enumerate(x_order):
        nr = rect(original[name], sizes[name])
        for other in x_order[:i]:
            pr = rect(original[other], sizes[other])
            if pr[1] <= nr[0] and min(nr[2], pr[2]) > max(nr[3], pr[3]) - NODE_GAP_Y:
                spatial_predecessors[name].append(other)
    for name in order:
        predecessors = [p for p in spatial_predecessors[name] if order_index[p] < order_index[name]]
        x = max([base_x] + [compact[p][0] + ports[p, name][0] - ports[p, name][2] + NODE_GAP_X for p in parents[name]]
                + [compact[p][0] + sizes[p][0] + NODE_GAP_X for p in predecessors])
        compact[name] = (x, original[name][1])
    for name in reversed(order):
        if not parents[name] and len(children[name]) == 1:
            target = children[name][0]
            offset = ports[name, target]
            compact[name] = (compact[target][0] + offset[2] - offset[0] - NODE_GAP_X,
                             compact[target][1] + relative_y(name, target))
    settle_y(compact, sizes, sorted(names, key=lambda n: (-compact[n][1], n)))
    if alignment != 'repair':
        candidates.append(('compact', compact))
        # A full squeeze can bend long wires across unrelated nodes. Intermediate
        # spacing often removes the empty area without creating those collisions.
        for fraction in (0.25, 0.5, 0.75):
            partial = {
                n: tuple(original[n][axis] + (compact[n][axis] - original[n][axis]) * fraction
                         for axis in (0, 1)) for n in names}
            settle_y(partial, sizes, sorted(names, key=lambda n: (-partial[n][1], n)))
            candidates.append((f'partial compaction {fraction}', partial))

    rank = {}
    for name in order:
        rank[name] = max([0] + [rank[p] + 1 for p in parents[name]])
    # Place short private branches immediately before the node that uses them.
    for name in reversed(order):
        if len(children[name]) == 1:
            rank[name] = rank[children[name][0]] - 1
    min_rank = min(rank.values())
    rank = {n: r - min_rank for n, r in rank.items()}
    columns = defaultdict(list)
    for n in names:
        columns[rank[n]].append(n)
    column_x, cursor = {}, base_x
    for level in sorted(columns):
        column_x[level] = cursor
        cursor += max(sizes[n][0] for n in columns[level]) + NODE_GAP_X
    if alignment == 'long_edges':
        candidates.extend(long_edge_candidates(original, sizes, forward, ports, rank, column_x))
    variants = () if alignment == 'repair' else ((2, 3) if alignment == 'centres' else (0, 1))
    for variant in variants:
        arranged = {n: (column_x[rank[n]], original[n][1]) for n in names}
        for level in columns:
            columns[level].sort(key=lambda n: (-original[n][1], n))
        for sweep in range(6):
            reverse = sweep % 2 == 1
            levels = sorted(columns, reverse=reverse)
            for level in levels:
                desired = {}
                for name in columns[level]:
                    adjacent = children[name] if reverse else parents[name]
                    centers = [(arranged[p][1] + relative_y(name, p, variant == 2)) if reverse else
                               (arranged[p][1] - relative_y(p, name, variant == 2)) for p in adjacent]
                    desired[name] = statistics.median(centers) if centers else arranged[name][1]
                if variant in (0, 2) or sweep > 0:
                    columns[level].sort(key=lambda n: (-desired[n] + sizes[n][1] / 2, n))
                if variant == 1:
                    placed = balanced_column(columns[level], desired, sizes)
                    shift = 0.0
                else:
                    cursor_y, placed = float('inf'), {}
                    for name in columns[level]:
                        y = min(desired[name], cursor_y)
                        placed[name] = y
                        cursor_y = y - sizes[name][1] - NODE_GAP_Y
                    shift = statistics.median(desired[n] - placed[n] for n in columns[level])
                for name in columns[level]:
                    arranged[name] = (column_x[level], placed[name] + shift)
            candidates.append((f'layered {variant}.{sweep}', dict(arranged)))

    baseline = scope_metrics(original, sizes, edges, ports, wires)
    best_label, best, best_score = 'original', original, baseline['score']
    # Multiple sweeps often converge to exactly the same coordinates.
    seen = {tuple(original[n] for n in names)}
    for label, candidate in candidates[1:]:
        key = tuple(candidate[n] for n in names)
        if key in seen:
            continue
        seen.add(key)
        report = scope_metrics(candidate, sizes, edges, ports, wires)
        # An overlap reduction must not introduce backwards links and vice versa.
        if report['backwards'] > baseline['backwards'] or report['overlaps'] > baseline['overlaps']:
            continue
        if tangles_worsened(baseline, report):
            continue
        movement = sum(math.dist(original[n], candidate[n]) for n in names)
        cost = report['score'] + movement * (0.0 if force else 0.12)
        improvement = baseline['score'] - cost
        threshold = 1.0 if report['overlaps'] < baseline['overlaps'] or report['backwards'] < baseline['backwards'] else baseline['score'] * 0.035
        if cost < best_score and (improvement > threshold or force):
            best_label, best, best_score = label, candidate, cost
    if alignment == 'repair':
        return best, best_label
    refined = refine_vertical_order(best, sizes, edges, ports, wires) if alignment == 'long_edges' else best
    if refined != best:
        best, best_label = refined, best_label + ' + neighbour order'
    tightened = tighten_horizontal(best, sizes, order, parents, children, ports)
    old_report = scope_metrics(best, sizes, edges, ports, wires)
    new_report = old_report if tightened == best else scope_metrics(tightened, sizes, edges, ports, wires)
    if (new_report['score'] < old_report['score'] * 0.965
            and new_report['overlaps'] <= old_report['overlaps']
            and new_report['backwards'] <= old_report['backwards']
            and not tangles_worsened(old_report, new_report)):
        best, best_label = tightened, best_label + ' + compact branches'
        old_report = new_report
    local = place_private_controls(best, sizes, children, ports, private_sources)
    new_report = old_report if local == best else scope_metrics(local, sizes, edges, ports, wires)
    if (new_report['score'] < old_report['score'] * 0.995
            and new_report['overlaps'] <= old_report['overlaps']
            and new_report['backwards'] <= old_report['backwards']
            and not tangles_worsened(old_report, new_report)):
        best, best_label = local, best_label + ' + local controls'
    shared = place_shared_controls(best, sizes, edges, ports, wires, shared_sources)
    if shared != best:
        best, best_label = shared, best_label + ' + shared controls'
    return best, best_label


def zone_members(tree):
    """Infer only nodes on a directed entry-to-exit path; leave ambiguity alone."""
    outgoing, incoming = defaultdict(set), defaultdict(set)
    for link in tree.links:
        if link.is_valid and not link.is_muted:
            outgoing[link.from_node.name].add(link.to_node.name)
            incoming[link.to_node.name].add(link.from_node.name)

    def reach(start, stop, neighbours):
        found, queue = set(), [start]
        while queue:
            name = queue.pop()
            if name in found:
                continue
            found.add(name)
            if name != stop:
                queue.extend(neighbours[name] - found)
        return found

    zones = []
    for node in tree.nodes:
        if 'Input' not in node.bl_idname:
            continue
        paired = getattr(node, 'paired_output', None)
        if paired and paired.id_data == tree:
            entry, exit_node = node.name, paired.name
            if entry in reach(exit_node, None, outgoing):
                continue
            members = reach(entry, exit_node, outgoing) & reach(exit_node, entry, incoming)
            zones.append((entry, exit_node, members - {entry, exit_node}))
    return zones


def zone_edges(tree):
    edges = []
    for entry, exit_node, members in zone_members(tree):
        edges.append((entry, exit_node))
        edges.extend((entry, n) for n in sorted(members))
        edges.extend((n, exit_node) for n in sorted(members))
    return edges


def layout_tree_steps(tree, force=False, budget=None, preserve_layout=None):
    """Lay out children first; frames are movable blocks in their parent's scope."""
    nodes = {n.name: n for n in tree.nodes}
    initial = {name: absolute_location(node) for name, node in nodes.items()}
    positions = dict(initial)
    sizes = {name: node_size(node) for name, node in nodes.items()}
    initial_sizes = dict(sizes)
    padding = frame_padding(nodes, initial, sizes)
    children = defaultdict(list)
    for name, node in nodes.items():
        children[node.parent.name if node.parent else None].append(name)
    links, wires = layout_connections(tree, sizes)
    layout_specs = wires + [(a, b, (sizes[a][0], -sizes[a][1] / 2, 0, -sizes[b][1] / 2))
                            for a, b in zone_edges(tree)]
    reports = []

    def whole_metrics(points):
        result = container_metrics(nodes, points, sizes, links, wires, padding)
        if preserve_layout is False:
            result['preserve_order'] = False
        return result

    global_before = whole_metrics(initial)

    def descendants(name):
        result, queue = [], [name]
        while queue:
            item = queue.pop()
            result.append(item)
            queue.extend(children.get(item, []))
        return result

    def process(parent):
        members = sorted(children[parent])
        for name in members:
            if nodes[name].type == 'FRAME' and children.get(name):
                yield from process(name)
        owner = {}
        for name in members:
            for descendant in descendants(name):
                owner[descendant] = name
        edges = [(owner[a], owner[b]) for a, b in links
                 if a in owner and b in owner and owner[a] != owner[b]]
        attachments = defaultdict(list)
        for a, b, offset in layout_specs:
            if a not in owner or b not in owner or owner[a] == owner[b]:
                continue
            aa, bb = owner[a], owner[b]
            if alignment == 'centres':
                offset = (sizes[a][0], -sizes[a][1] / 2, 0, -sizes[b][1] / 2)
            attachments[aa, bb].append((positions[a][0] + offset[0] - positions[aa][0],
                                        positions[a][1] + offset[1] - positions[aa][1],
                                        positions[b][0] + offset[2] - positions[bb][0],
                                        positions[b][1] + offset[3] - positions[bb][1]))
        scope_wires = [(owner[a], owner[b], (positions[a][0] + o[0] - positions[owner[a]][0],
                                            positions[a][1] + o[1] - positions[owner[a]][1],
                                            positions[b][0] + o[2] - positions[owner[b]][0],
                                            positions[b][1] + o[3] - positions[owner[b]][1]))
                       for a, b, o in wires if a in owner and b in owner and owner[a] != owner[b]]
        ports = {edge: (max(v[0] - v[2] for v in values), statistics.median(v[1] for v in values),
                       0.0, statistics.median(v[3] for v in values))
                 for edge, values in attachments.items()}
        local = {name: positions[name] for name in members}
        local_sizes = {name: sizes[name] for name in members}
        private, shared = [], []
        for name in members:
            node = nodes[name]
            if node.type in {'FRAME', 'REROUTE'} or any(s.is_linked for s in node.inputs):
                continue
            targets = {l.to_node for s in node.outputs for l in s.links if l.is_valid and not l.is_muted}
            if len(targets) == 1 and next(iter(targets)).parent == node.parent:
                private.append(name)
            elif len(targets) > 1:
                shared.append(name)
        loose = [n for n in members if nodes[n].type == 'REROUTE'
                 and not nodes[n].inputs[0].is_linked and not nodes[n].outputs[0].is_linked]
        active = {n: p for n, p in local.items() if n not in loose}
        chosen, label = solve_scope(active, local_sizes, edges, force, ports, scope_wires, alignment, private, shared)
        if loose:
            chosen = dict(chosen)
            for n in loose:
                x, y = local[n]
                for other in sorted(chosen, key=lambda m: -chosen[m][1]):
                    box = rect(chosen[other], local_sizes[other])
                    if overlaps(rect((x, y), local_sizes[n]), box, 24):
                        y = box[3] - 24
                chosen[n] = (x, y)
        before = scope_metrics(local, local_sizes, edges, ports, scope_wires)
        after = scope_metrics(chosen, local_sizes, edges, ports, scope_wires)
        for name in members:
            dx, dy = chosen[name][0] - positions[name][0], chosen[name][1] - positions[name][1]
            for descendant in descendants(name):
                x, y = positions[descendant]
                positions[descendant] = (x + dx, y + dy)
        if parent and members and nodes[parent].shrink:
            box = bounds([rect(positions[name], sizes[name]) for name in members])
            left, right, top, bottom = padding[parent]
            positions[parent] = (box[0] - left, box[2] + top)
            sizes[parent] = (box[1] - box[0] + left + right, box[2] - box[3] + top + bottom)
        reports.append(dict(scope=parent or 'Root', candidate=label, before=before, after=after))
        yield dict(stage='Planning ' + (parent or 'root') + ' (' + alignment + ')', redraw=False)

    def candidate_steps():
        yield from process(None)
        return whole_metrics(positions)

    # Compare complete plans: independently optimal frame choices can make a poor
    # combined layout. Include a gentle repair alongside both placement strategies.
    best = (dict(initial), dict(initial_sizes), [], global_before, 'original')
    ordinary = {n for n in nodes if nodes[n].type not in {'FRAME', 'REROUTE'} and not nodes[n].parent}
    runs = list(chain_runs(ordinary, links))
    best_cost = global_before['score'] + chain_cost(initial, sizes, runs)
    plans = ['repair', 'sockets', 'centres', 'long_edges']
    stable = set()
    if not force and not padding and (not global_before['preserve_order']
                                     or global_before['backwards'] or global_before['overlaps']):
        branches = [part for part in connected_branches(nodes, links) if len(part) > 1]
        if len(branches) > 1:
            for branch in branches:
                local = {n: initial[n] for n in branch}
                paths = [w for w in wires if w[0] in branch]
                q = scope_metrics(local, sizes, [], wires=paths)
                if not q['overlaps'] and not q['backwards'] and q['excess_gap'] <= len(branch) * NODE_GAP_X * 2:
                    stable.update(branch)
            if stable and len(stable) < sum(map(len, branches)):
                plans.insert(1, 'branches')
    global _ACTIVE_SEARCH
    for alignment in plans:
        positions, sizes, reports = dict(initial), dict(initial_sizes), []
        aborted = False
        candidate = candidate_steps()
        while True:
            started = time.perf_counter()
            if budget is not None:
                # A candidate may span many frames. Yield between completed scopes
                # without losing their work; only a complete plan may be applied.
                budget.deadline = started + min(1.0, budget.remaining)
            complete = False
            try:
                _ACTIVE_SEARCH = budget
                check_search_budget()
                update = next(candidate)
            except StopIteration as done:
                global_after, complete = done.value, True
            except SearchLimitReached:
                aborted = True
            finally:
                _ACTIVE_SEARCH = None
                if budget is not None:
                    budget.remaining = max(0.0, budget.remaining - (time.perf_counter() - started))
                    budget.limited = budget.remaining <= 0
            if aborted or complete:
                candidate.close()
                break
            yield update
        if aborted:
            yield dict(stage='Keeping completed candidates', redraw=False)
            if budget.limited:
                break
            continue
        if runs and alignment != 'repair':
            level = straighten_runs(positions, sizes, runs)
            if level != positions:
                aligned = whole_metrics(level)
                if (aligned['score'] <= global_after['score']
                        and all(aligned[k] <= global_after[k] for k in ('overlaps', 'backwards', 'crossings', 'wire_node_hits'))):
                    positions, global_after = level, aligned
        movement = sum(math.dist(initial[n], positions[n]) for n in nodes if nodes[n].type != 'FRAME')
        # On readable graphs, moving an established branch needs a substantial
        # benefit. Small wire-score gains should not relocate whole input stacks.
        movement_weight = 0.0 if force else (50.0 if global_before['preserve_order'] and preserve_layout is not False else 0.12)
        cost = global_after['score'] + movement * movement_weight + chain_cost(positions, sizes, runs)
        # Protect well-ordered islands even if a pile elsewhere makes the
        # whole tree look messy. A hard collision still outweighs this cost.
        cost += min(50000, sum(50 * math.dist(initial[n], positions[n]) for n in stable))
        if (cost < best_cost and global_after['backwards'] <= global_before['backwards']
                and global_after['overlaps'] <= global_before['overlaps']
                and not tangles_worsened(global_before, global_after)):
            best = (positions, sizes, reports, global_after, alignment)
            best_cost = cost
        yield dict(stage='Comparing ' + alignment, redraw=False)
    positions, sizes, reports, global_after, alignment = best
    reports.append(dict(scope='Whole tree', candidate=alignment, before=global_before, after=global_after))
    # Parent-relative locations can be assigned in any order from absolute targets.
    for name, node in nodes.items():
        parent_xy = positions[node.parent.name] if node.parent else (0, 0)
        node.location = (positions[name][0] - parent_xy[0], positions[name][1] - parent_xy[1])
        if node.type == 'FRAME' and node.shrink and children.get(name):
            node.width, node.height = sizes[name]
    moved = sum(math.dist(initial[n], positions[n]) > 1 for n in nodes if nodes[n].type != 'FRAME')
    return moved, reports


def finish_steps(steps):
    while True:
        try:
            next(steps)
        except StopIteration as done:
            return done.value


def layout_tree(tree, force=False):
    return finish_steps(layout_tree_steps(tree, force))


def checked_layout_steps(tree, force, budget, drawn, preserve_layout=None):
    saved = capture_layout(tree)
    before = tree_quality(tree) if drawn else None
    if before is not None and preserve_layout is False:
        before['preserve_order'] = False
    try:
        moved, reports = yield from layout_tree_steps(tree, force, budget, preserve_layout)
        if drawn:
            yield dict(stage='Checking drawn layout', redraw=True)
            after = tree_quality(tree)
            if layout_regressed(before, after) and restore_layout(tree, saved):
                yield dict(stage='Restoring better layout', redraw=True)
                reports.append(dict(scope='Whole tree', candidate='restored after redraw', before=before, after=tree_quality(tree)))
                moved = 0
            else:
                reports.append(dict(scope='Whole tree', candidate='validated after redraw', before=before, after=after))
    except GeneratorExit:
        restore_layout(tree, saved)
        raise
    return moved, reports


def connected_branches(names, edges):
    neighbours = {n: set() for n in names}
    for a, b in edges:
        neighbours[a].add(b)
        neighbours[b].add(a)
    seen = set()
    for root in sorted(names):
        if root in seen:
            continue
        branch, queue = {root}, [root]
        while queue:
            adjacent = neighbours[queue.pop()] - branch
            branch.update(adjacent)
            queue.extend(adjacent)
        seen.update(branch)
        yield branch


def branch_flow_proposals(positions, sizes, edges, wires):
    # Cycles elsewhere in a material must not block an independent chain.
    broken = {a for a, b, (ax, _, bx, _) in wires
              if positions[b][0] + bx < positions[a][0] + ax - 12}
    for branch in connected_branches(positions, edges):
        if not broken.intersection(branch):
            continue
        local = {n: positions[n] for n in sorted(branch)}
        links = [(a, b) for a, b in edges if a in branch]
        paths = [w for w in wires if w[0] in branch]
        for trial in flow_proposals(local, sizes, links, paths):
            yield positions | trial


def flow_proposals(positions, sizes, links, wires):
    """Open a gap at a backward link; push neighbours only when necessary."""
    order, forward, feedback = dag_order(positions, links, positions)
    if feedback:
        return
    distances = {}
    for a, b, (ax, _, bx, _) in wires:
        distances[a, b] = max(distances.get((a, b), 0), ax - bx)
    incoming, outgoing = defaultdict(list), defaultdict(list)
    broken = set()
    for a, b in sorted(set(forward)):
        span = distances.get((a, b), sizes[a][0])
        current = positions[b][0] - positions[a][0]
        if (a, b) in distances and current < span - 12:
            broken.add((a, b))
        # Other links may give up empty space, but never reverse or get worse.
        required = min(current, span + 48)
        incoming[b].append((a, required))
        outgoing[a].append((b, required))
    if not broken:
        return
    for target in ([None] + sorted(broken) if len(broken) > 1 else [None]):
        for gap in (NODE_GAP_X, 48):
            def distance(a, b, d):
                return distances[a, b] + gap if ((a, b) == target or
                            (target is None and (a, b) in broken)) else d

            left, right = dict(positions), dict(positions)
            for n in order:
                x, y = right[n]
                right[n] = (max([x] + [right[a][0] + distance(a, n, d)
                                       for a, d in incoming[n]]), y)
            for n in reversed(order):
                x, y = left[n]
                left[n] = (min([x] + [left[b][0] - distance(n, b, d)
                                      for b, d in outgoing[n]]), y)
            yield left
            yield right
            yield {n: ((left[n][0] + right[n][0]) / 2, y) for n, (x, y) in positions.items()}


def obstruction_proposals(positions, sizes, wires, nodes):
    """Try sliding a blocking node just clear of the visible part of a noodle."""
    for a, b, (ax, ay, bx, by) in wires:
        start = positions[a][0] + ax, positions[a][1] + ay
        end = positions[b][0] + bx, positions[b][1] + by
        if end[0] <= start[0]:
            continue
        path = wire_points(start, end)
        for name, (x, y) in positions.items():
            if name in (a, b) or nodes[name].type in {'FRAME', 'REROUTE'}:
                continue
            w, h = sizes[name]
            if x >= end[0] or x + w <= start[0]:
                continue
            inset = (x + 6, x + w - 6, y - 6, y - h + 6)
            if not any(segment_hits_rect(p, q, inset) for p, q in zip(path, path[1:])):
                continue
            ys = [v[1] for p, q in zip(path, path[1:]) if p[0] < x + w and q[0] > x for v in (p, q)]
            for top in (min(ys) - 24, max(ys) + h + 24):
                if abs(y - top) > 150:
                    continue
                box = rect((x, top), (w, h))
                if not any(overlaps(box, rect(p, sizes[n]), 28) for n, p in positions.items()
                           if n != name and nodes[n].type != 'FRAME'):
                    trial = dict(positions)
                    trial[name] = (x, top)
                    yield trial


def local_repair_steps(tree, budget, drawn, previous, original):
    """Finish a bounded search before touching Blender, then check drawn bounds."""
    if not previous or (budget and budget.remaining <= 0) or (
            not previous['backwards'] and previous['wire_node_hits'] < 3):
        return
    nodes = {n.name: n for n in tree.nodes}
    positions = {n: absolute_location(node) for n, node in nodes.items()}
    sizes = {n: node_size(node) for n, node in nodes.items()}
    padding = frame_padding(nodes, positions, sizes)
    edges, wires = layout_connections(tree, sizes)
    initial = quality = container_metrics(nodes, positions, sizes, edges, wires, padding)
    saved = capture_layout(tree)
    fixed = set()
    for n, node in nodes.items():
        parent = node.parent
        while parent:
            if not parent.shrink:
                fixed.add(n)
                break
            parent = parent.parent
    start = time.perf_counter()
    for _ in range(16):
        best = positions
        cost = quality['score']
        if quality['backwards']:
            proposals = branch_flow_proposals(positions, sizes, edges, wires)
        elif quality['wire_node_hits'] >= 3:
            proposals = obstruction_proposals(positions, sizes, wires, nodes)
        else:
            break
        seen = set()
        for trial in proposals:
            if budget and time.perf_counter() - start > 0.035:
                budget.remaining -= time.perf_counter() - start
                if budget.remaining <= 0:
                    budget.limited = True
                    return
                yield dict(stage='Checking local repairs', redraw=False)
                start = time.perf_counter()
            delta = tuple((n, trial[n]) for n in positions if positions[n] != trial[n])
            if not delta or delta in seen or any(n in fixed for n, xy in delta):
                continue
            seen.add(delta)
            # Limit expensive whole-tree checks, not the number of nodes eligible.
            if len(seen) > max(8, 16000 // max(1, len(nodes) + len(wires))):
                break
            report = container_metrics(nodes, trial, sizes, edges, wires, padding)
            score = report['score'] + sum(math.dist(positions[n], xy) for n, xy in delta)
            goal = 'backwards' if quality['backwards'] else 'wire_node_hits'
            if (score < cost and report[goal] < quality[goal]
                    and all(report[k] <= quality[k] for k in ('body_overlaps', 'frame_overlaps', 'backwards', 'crossings', 'wire_node_hits'))
                    and not tangles_worsened(initial, report)):
                best, cost, best_report = trial, score, report
        if best is positions:
            break
        positions, quality = best, best_report
    if budget:
        budget.remaining -= time.perf_counter() - start
        if budget.remaining <= 0:
            budget.limited = True
            return
    if quality is initial:
        return
    try:
        for n, xy in positions.items():
            if xy != saved[n][0]:
                set_absolute_location(nodes[n], xy)
        if drawn:
            yield dict(stage='Checking local repairs', redraw=True)
        actual = tree_quality(tree)
        if (layout_regressed(initial, actual) or cleanup_regressed(original, actual)
                or any(actual[k] > initial[k]
                for k in ('body_overlaps', 'frame_overlaps', 'crossings', 'wire_node_hits'))):
            restore_layout(tree, saved)
            if drawn:
                yield dict(stage='Restoring previous layout', redraw=True)
            return
        return dict(scope='Whole tree', candidate='local repairs', before=initial, after=actual, iteration=11)
    except (GeneratorExit, Exception):
        restore_layout(tree, saved)
        raise


def intact_layout_steps(tree, original, budget, force):
    """Trial on the original topology. No rewiring or persistent trial moves."""
    saved = capture_layout(tree)
    best, quality = saved, original
    allowance = min(1.0, budget.remaining * 0.16) if budget else 1.0
    trial = SearchBudget(allowance)
    try:
        for _ in range(2):
            if trial.remaining <= 0:
                break
            # Topology and socket visibility stay fixed. Reuse measured dimensions
            # during planning, then validate the winning plan after a real redraw.
            moved, reports = yield from checked_layout_steps(tree, force, trial, False, original['preserve_order'])
            current = reports[-1]['after']
            if not moved:
                repair = yield from local_repair_steps(tree, trial, False, current, original)
                if repair:
                    current = repair['after']
            if current['score'] < quality['score'] and not cleanup_regressed(original, current):
                best, quality = capture_layout(tree), current
            if not moved:
                break
    finally:
        restore_layout(tree, saved)
        if budget:
            budget.remaining -= allowance - max(0, trial.remaining)
    return best, quality


def cleanup_steps(tree, force=False, preset=None, drawn=False, search_seconds=None, options=None):
    options = cleanup_options(options)
    started = time.perf_counter()
    if tree is None or tree.bl_idname not in SUPPORTED_TREE_TYPES:
        raise ValueError('Open a Geometry Nodes, Shader, or Compositor tree')
    if not getattr(tree, 'is_editable', True):
        raise ValueError('This node tree is linked and cannot be edited')
    warnings = []
    budget = SearchBudget(search_seconds) if search_seconds is not None else None
    DIRTY_DIMENSIONS.clear()
    mode = preset or CLEANUP_PRESET
    starting_quality = tree_quality(tree)
    preserve_layout = starting_quality['preserve_order']
    checkpoint = capture_cleanup(tree) if mode != 'SAFE' else None
    checkpoint_quality = starting_quality if checkpoint else None
    original_layout = capture_layout(tree) if drawn and mode == 'SAFE' else None
    original_quality = starting_quality if original_layout else None
    best_layout, best_quality = original_layout, original_quality
    alternative = None
    if checkpoint and options['remove_reroutes'] and any(
            n.type == 'REROUTE' and not protected_reroute(n) for n in tree.nodes) and (
            not budget or budget.remaining > 0.2):
        alternative = yield from intact_layout_steps(tree, starting_quality, budget, force)
    reroutes = flatten_reroutes(tree, warnings) if options['remove_reroutes'] and mode != 'SAFE' else 0
    sources, tidied = 0, 0
    initial = {n.name: absolute_location(n) for n in tree.nodes if n.type != 'FRAME'}
    scopes = []
    if mode != 'SAFE':
        # Judge source distance after arranging the original nodes, not from the
        # arbitrary coordinates of a pasted pile or an artificially stretched tree.
        tidied += tidy_group_inputs(tree, options)
        if drawn:
            yield dict(stage='Measuring prepared nodes', redraw=True)
            DIRTY_DIMENSIONS.clear()
        _, provisional = yield from checked_layout_steps(tree, force, budget, drawn, preserve_layout)
        scopes.extend(dict(report, iteration=0) for report in provisional)
        if not reroutes:
            alternative = (capture_layout(tree), provisional[-1]['after'])
    for iteration in range(4):
        if budget is not None and budget.limited:
            break
        new_sources = localize_sources(tree, warnings, options) if mode != 'SAFE' else 0
        sources += new_sources
        tidied += tidy_group_inputs(tree, options) if mode != 'SAFE' else 0
        if drawn and (new_sources or DIRTY_DIMENSIONS):
            yield dict(stage='Measuring local controls', redraw=True)
            DIRTY_DIMENSIONS.clear()
        changed, pass_reports = yield from checked_layout_steps(tree, force, budget, drawn, preserve_layout)
        scopes.extend(dict(report, iteration=iteration + 1) for report in pass_reports)
        if mode == 'SAFE' and not changed:
            repair = yield from local_repair_steps(tree, budget, drawn, pass_reports[-1]['after'], starting_quality)
            if repair:
                scopes.append(repair)
                changed = True
        if original_layout:
            quality = tree_quality(tree)
            if not layout_regressed(original_quality, quality) and quality['score'] < best_quality['score']:
                best_layout, best_quality = capture_layout(tree), quality
        if not changed and not new_sources:
            break
    if best_layout and layout_regressed(best_quality, tree_quality(tree)):
        restore_layout(tree, best_layout)
        yield dict(stage='Keeping best drawn layout', redraw=True)
        scopes.append(dict(scope='Whole tree', candidate='best drawn checkpoint',
                           before=original_quality, after=tree_quality(tree), iteration=5))
    restored = fallback = False
    modified = tree_quality(tree)
    if checkpoint and (not budget or budget.remaining > 0) and not cleanup_regressed(starting_quality, modified):
        repair = yield from local_repair_steps(tree, budget, drawn, modified, starting_quality)
        if repair:
            scopes.append(repair)
            modified = repair['after']
    use_intact = (alternative and (sources or reroutes)
                  and not cleanup_regressed(starting_quality, alternative[1])
                  and prefer_intact_layout(alternative[1], modified))
    if checkpoint and (use_intact or cleanup_regressed(checkpoint_quality, modified)):
        restore_cleanup(tree, checkpoint)
        reroutes = sources = tidied = 0
        restored = fallback = True
        if use_intact:
            restore_layout(tree, alternative[0])
            tidied = tidy_group_inputs(tree, options)
            restored = False
        else:
            warnings.append('Kept original connections: full cleanup did not improve overall readability')
        yield dict(stage='Checking original connections', redraw=True)
        if drawn:
            DIRTY_DIMENSIONS.clear()
        if use_intact and cleanup_regressed(starting_quality, tree_quality(tree)):
            restore_cleanup(tree, checkpoint)
            restored, tidied = True, 0
            yield dict(stage='Restoring original tree', redraw=True)
        scopes.append(dict(scope='Whole tree', candidate='restored complete cleanup',
                           before=checkpoint_quality, after=tree_quality(tree), iteration=6))
        for fallback_pass in range(4):
            if budget is not None and budget.remaining <= 0:
                break
            changed, fallback_reports = yield from checked_layout_steps(tree, force, budget, drawn, preserve_layout)
            scopes.extend(dict(report, iteration=7 + fallback_pass) for report in fallback_reports)
            restored &= not bool(changed)
            if not changed:
                break
    if fallback and (not budget or budget.remaining > 0):
        previous = next((s['after'] for s in reversed(scopes) if s['scope'] == 'Whole tree'), None)
        repair = yield from local_repair_steps(tree, budget, drawn, previous, starting_quality)
        if repair:
            scopes.append(repair)
            restored = False
    coloured = colour_controls(tree, options, warnings) if mode != 'SAFE' else 0
    moved = sum(math.dist(p, absolute_location(tree.nodes[n])) > 1 for n, p in initial.items())
    result = dict(tree=tree.name, moved=moved, reroutes_removed=reroutes, inputs_tidied=tidied,
                  local_sources=sources, colours_changed=coloured, warnings=sorted(set(warnings)), scopes=scopes,
                  budget_limited=bool(budget and (budget.limited or budget.stage_limited)),
                  seconds=round(time.perf_counter() - started, 3))
    result['restored_original'] = restored
    result['layout_only_fallback'] = fallback
    result['message'] = ('Original tree kept; no safe readability improvement found' if restored else
                         f'Layout updated: {moved} nodes moved, {sources} local inputs'
                         if moved or sources or reroutes or tidied else
                         'Layout checked; no better candidate found')
    if coloured:
        result['message'] = (f'Layout updated: {moved} nodes moved, {sources} local inputs; '
                             f'colours updated on {coloured} controls')
    final = tree_quality(tree) if fallback else modified
    if final.get('overlaps') or final.get('backwards'):
        warnings.append(f"Remaining: {final.get('overlaps', 0)} overlaps, {final.get('backwards', 0)} backwards links")
    if budget and (budget.limited or budget.stage_limited):
        warnings.append('Search budget reached; kept the best complete layout')
    result['warnings'] = sorted(set(warnings))
    print(result['message'])
    return result


def cleanup_tree(tree, force=False, preset=None, search_seconds=None, options=None):
    return finish_steps(cleanup_steps(tree, force, preset, search_seconds=search_seconds, options=options))


def execute_with_override():
    return cleanup_tree(get_active_node_tree())
