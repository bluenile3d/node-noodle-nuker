bl_info = {
    "name": "Node Noodle Nuker",
    "author": "BLUE NILE 3D",
    "version": (0, 9, 0),
    "blender": (5, 2, 0),
    "location": "Node Editor > Right Click > Clean Up Entire Node Tree",
    "description": "One-button cleanup for messy Geometry Nodes, Shader, and Compositor node trees.",
    "category": "Node",
}

import bpy
import time

from . import noodle_nuker_core

ACTIVE_OPERATORS = {}
LAST_RESULT = None


def option_properties(*, temporary=False):
    fields = {
        'local_group_inputs': ('Create Local Group Inputs', 'Create nearby copies for distant consumers; disabling does not merge existing nodes'),
        'match_input_colours': ('Match Group Input Colours', 'Match nodes exposing the same single connected interface output, not equal values'),
        'highlight_shared_sources': ('Highlight Shared Sources', 'Colour output-only controls feeding multiple nodes, without duplicating editable values'),
        'preserve_existing_colours': ('Preserve Existing Colours', 'Keep artist colours; only update colours owned by this add-on'),
        'remove_reroutes': ('Simplify Reroutes', 'Remove plain, complete reroute paths only when safe and readable'),
        'hide_unused_outputs': ('Hide Unused Group Sockets', 'Keep connected Group Inputs open and hide their unused outputs'),
        'local_field_sources': ('Create Local Position / Index Nodes', 'Allow nearby copies of these stateless geometry fields only'),
    }
    defaults = noodle_nuker_core.cleanup_options()
    flags = {'SKIP_SAVE'} if temporary else set()
    props = {key: bpy.props.BoolProperty(name=label, description=description, default=defaults[key], options=flags)
             for key, (label, description) in fields.items()}
    props['preset'] = bpy.props.EnumProperty(name='Cleanup', default='DEEP', options=flags, items=[
        ('DEEP', 'Full Cleanup', 'Arrange nodes using the selected cleanup and colouring options'),
        ('SAFE', 'Layout Only', 'Move nodes without changing connections, colours or socket visibility')])
    return props


class NNN_Preferences(bpy.types.AddonPreferences):
    bl_idname = __package__
    __annotations__ = option_properties()

    def draw(self, context):
        draw_options(self.layout, self)


def draw_options(layout, settings, tree=None):
    layout.prop(settings, 'preset')
    if settings.preset == 'SAFE':
        return
    groups = tree is None or any(n.type == 'GROUP_INPUT' for n in tree.nodes)
    if groups:
        layout.prop(settings, 'local_group_inputs')
        layout.prop(settings, 'hide_unused_outputs')
    if tree is None or tree.bl_idname == 'GeometryNodeTree':
        layout.prop(settings, 'local_field_sources')
    # Keep this visible in F9 even when the last run removed every reroute.
    layout.prop(settings, 'remove_reroutes')
    layout.separator()
    if groups:
        layout.prop(settings, 'match_input_colours')
    layout.prop(settings, 'highlight_shared_sources')
    if (groups and settings.match_input_colours) or settings.highlight_shared_sources:
        layout.prop(settings, 'preserve_existing_colours')


class NNN_OT_cleanup_active_node_tree(bpy.types.Operator):
    bl_idname = "node.noodle_nuke_cleanup_active"
    bl_label = "Clean Up Entire Node Tree"
    bl_description = "Node Noodle Nuker: organize the entire tree currently open, regardless of selection"
    bl_options = {"REGISTER", "UNDO"}

    __annotations__ = option_properties(temporary=True)

    def capture_options(self, context):
        entry = context.preferences.addons.get(__package__)
        settings = entry.preferences if entry else None
        for key in ('preset', *noodle_nuker_core.cleanup_options()):
            if settings is not None and not self.properties.is_property_set(key):
                setattr(self, key, getattr(settings, key))
        return {key: getattr(self, key) for key in noodle_nuker_core.cleanup_options()}

    def draw(self, context):
        draw_options(self.layout, self, noodle_nuker_core.get_active_node_tree(context))

    @classmethod
    def poll(cls, context):
        tree = noodle_nuker_core.get_active_node_tree(context)
        return bool(tree and tree.is_editable and tree.nodes and tree.as_pointer() not in ACTIVE_OPERATORS)

    def finish_report(self, results):
        moved = max(r['moved'] for r in results)
        sources = sum(r['local_sources'] for r in results)
        warnings = {w for r in results for w in r['warnings'] if not w.startswith('Remaining:')}
        warnings.update(w for w in results[-1]['warnings'] if w.startswith('Remaining:'))
        warnings = sorted(warnings)
        message = f"Layout updated: {moved} nodes moved, {sources} local inputs"
        coloured = sum(r.get('colours_changed', 0) for r in results)
        if not any(r['moved'] or r['local_sources'] or r['reroutes_removed'] or r['inputs_tidied'] for r in results):
            message = results[-1]['message']
        elif not moved and not sources:
            message = f"Tidied {sum(r['inputs_tidied'] for r in results)} Group Inputs; removed {sum(r['reroutes_removed'] for r in results)} reroutes"
        if coloured:
            message = results[-1]['message']
        self.report({'WARNING'} if warnings else {'INFO'}, message + ('. ' + '; '.join(warnings) if warnings else ''))

    def invoke(self, context, event):
        self._tree = noodle_nuker_core.get_active_node_tree(context)
        self._area, self._workspace = context.area, context.workspace
        options = self.capture_options(context)
        self._job = noodle_nuker_core.cleanup_steps(self._tree, preset=self.preset, drawn=True,
                                                   search_seconds=noodle_nuker_core.MAX_SEARCH_SECONDS, options=options)
        self._stop_requested, self._steps = False, 0
        self._timer = context.window_manager.event_timer_add(0.06, window=context.window)
        self._ready_at = time.monotonic() + 0.1
        ACTIVE_OPERATORS[self._tree.as_pointer()] = self
        context.window_manager.progress_begin(0, 100)
        context.window_manager.modal_handler_add(self)
        self._area.tag_redraw()
        return {'RUNNING_MODAL'}

    def complete(self, context, result=None):
        global LAST_RESULT
        context.window_manager.event_timer_remove(self._timer)
        context.window_manager.progress_end()
        self._workspace.status_text_set(None)
        ACTIVE_OPERATORS.pop(self._tree.as_pointer(), None)
        self._area.tag_redraw()
        LAST_RESULT = result if result is not None else dict(tree=self._tree.name, error='Cleanup failed')
        if result is not None:
            self.finish_report([result])
        return {'FINISHED'}

    def modal(self, context, event):
        if event.type == 'ESC':
            self._stop_requested = True
        if self._stop_requested:
            self._job.close()
            self.report({'INFO'}, 'Cleanup stopped; completed changes kept. Undo restores the operation')
            return self.complete(context, dict(tree=self._tree.name, stopped=True, moved=0,
                local_sources=0, reroutes_removed=0, inputs_tidied=0, warnings=[], scopes=[],
                message='Cleanup stopped; completed changes kept. Undo restores the operation'))
        if event.type != 'TIMER' or time.monotonic() < self._ready_at:
            return {'RUNNING_MODAL'}
        try:
            # Small frame scopes need no redraw. Share one timer tick until
            # Blender must measure new bounds or return control to the user.
            deadline = time.monotonic() + 0.012
            while True:
                step = next(self._job)
                self._steps += 1
                if step.get('redraw') or time.monotonic() >= deadline:
                    break
            context.window_manager.progress_update(min(95, self._steps * 3))
            self._workspace.status_text_set('Node Noodle Nuker: ' + step['stage'] + ' | Esc to stop')
            self._ready_at = time.monotonic() + (0.2 if step.get('redraw') else 0.06)
            self._area.tag_redraw()
        except StopIteration as done:
            return self.complete(context, done.value)
        except Exception as exc:
            self._job.close()
            self.report({'ERROR'}, f"Cleanup stopped: {exc}. Undo to restore the previous state")
            return self.complete(context)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        self._tree = noodle_nuker_core.get_active_node_tree(context)
        try:
            options = self.capture_options(context)
            result = noodle_nuker_core.cleanup_tree(self._tree, preset=self.preset,
                                                    search_seconds=noodle_nuker_core.MAX_SEARCH_SECONDS, options=options)
            self.finish_report([result])
        except Exception as exc:
            self.report({'ERROR'}, f"Cleanup stopped: {exc}. Undo to restore the previous state")
        return {"FINISHED"}


def draw_node_menu(self, context):
    if not NNN_OT_cleanup_active_node_tree.poll(context):
        return
    self.layout.separator()
    row = self.layout.row()
    # Menus otherwise execute synchronously, skipping timer-driven redraws.
    row.operator_context = 'INVOKE_REGION_WIN'
    row.operator(NNN_OT_cleanup_active_node_tree.bl_idname, icon="NODETREE")


classes = (
    NNN_Preferences,
    NNN_OT_cleanup_active_node_tree,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.NODE_MT_node.append(draw_node_menu)
    bpy.types.NODE_MT_context_menu.append(draw_node_menu)


def unregister():
    bpy.types.NODE_MT_context_menu.remove(draw_node_menu)
    bpy.types.NODE_MT_node.remove(draw_node_menu)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
