"""Run inside a session's netns with DISPLAY set: prints the display size and every managed top-level
window (viewable, not override-redirect) with its geometry and class, as JSON."""
import json
from Xlib import X, display, error
d = display.Display()
root = d.screen().root
g = root.get_geometry()
out = {"display": [g.width, g.height], "windows": []}
for w in root.query_tree().children:
    try:
        a = w.get_attributes()
        if a.override_redirect or a.map_state != X.IsViewable:
            continue
        wg = w.get_geometry()
        if wg.width <= 1:
            continue
        cls = w.get_wm_class()
        out["windows"].append({"id": w.id, "geom": [wg.x, wg.y, wg.width, wg.height],
                               "class": list(cls) if cls else None, "transient": bool(w.get_wm_transient_for())})
    except error.XError:
        pass
net = d.intern_atom("_NET_SUPPORTING_WM_CHECK")
out["wm"] = bool(root.get_full_property(net, X.AnyPropertyType))
print(json.dumps(out))
