# Stage 4 · Finishing with the agent interface

These examples run in the Python engine. Install the `cinema` extra. Send each JSON object separately to `python3 -m cutforge run --root WORK` on standard input, or wrap each object as the existing MCP tool's `data` argument. Use a fresh working folder. The original standalone browser build has a separate recipe format.

## A working grade from scratch

This fixture creates a 33-point identity cube. To test a 65-point grid instead, set `n = 65` and change `size` in the edit to 65. Both use red as the fastest-changing axis. Run this code inside `WORK`.

```python
n = 33
with open("identity.cube", "x", encoding="ascii") as table:
    print("LUT_3D_SIZE", n, file=table)
    axis = [str(i / (n - 1)) for i in range(n)]
    for b in axis:
        for g in axis:
            table.writelines(f"{r} {g} {b}\n" for r in axis)
```

Create two short shots. The solid colors are sRGB graphics. For actual footage, assign the correct OCIO input name to each layer's `input_space` or specify a project default with `color.input`.

```json
{
  "command": "create",
  "out": "base.json",
  "data": {
    "version": 1, "width": 256, "height": 144, "frames": 12, "fps": "24",
    "color": {
      "mode": "aces", "version": "2.0",
      "config": "studio-config-v4.0.0_aces-v2.0_ocio-v2.5",
      "grading": "ACEScct", "output": "rec709"
    },
    "assets": {"chart": "identity.cube"},
    "layers": [
      {"id": "a", "duration": 6, "solid": "#c05138"},
      {"id": "b", "start": 6, "duration": 6, "solid": "#b46a53"}
    ],
    "delivery": {"preset": "prores_422_hq"}
  }
}
```

Apply one edit with a ten-number CDL, a LUT and a hue-dependent saturation curve. The qualifier on the last node selects by HSL in the incoming working image. The curve itself runs in the declared grading space.

```json
{
  "command": "edit", "project": "base.json", "out": "grade.json",
  "operations": [
    {"op": "set", "id": "a", "values": {"effects": [
      {"op": "cdl", "name": "balance", "style": "no_clamp",
       "values": [1.01, 1, 0.99, 0, 0, 0, 1, 1, 1, 0.98]},
      {"op": "lut", "name": "chart", "asset": "chart", "size": 33,
       "space": "ACEScct", "interpolation": "tetrahedral"},
      {"op": "curves", "name": "red", "hue_vs_sat": [[0, 0.9], [90, 1], [270, 1]],
       "qualifier": {"model": "hsl", "hue": 10, "width": 60, "feather": 10,
                     "saturation": [0.05, 1], "lightness": [0.02, 0.95]}}
    ]}}
  ]
}
```

```json
{"command":"read","project":"grade.json"}
```

For the CLI response, inspect `result.project.layers[0].effects[0].values` and `.style`. The numbers are red, green and blue slope, then RGB offset, RGB power and one saturation value. Readback preserves the stored representation. An external CDL stores the asset reference and optional correction ID. Use inline `values` for direct numeric readback.

For each channel form `x = input × slope + offset`. Style `v1.2` clamps x to [0, 1] before raising it to the channel power. Style `no_clamp` leaves negative x unchanged and applies the power elsewhere. Compute Y from those three results using weights 0.2126, 0.7152 and 0.0722. Each output is `Y + saturation × (channel − Y)`. Only `v1.2` clamps the final result to [0, 1]. The compact ten-number form requires an explicit style. Legacy named parameters and external files remain supported.

## Copy a grade, read it and undo it

Capture a display preview and the selected clip's effects. The response supplies `operations` to register the still. Run those operations through `edit` to make an undoable project revision. The following registration is specific to the example above.

```json
{"command":"gallery","project":"grade.json","id":"a","at":2,"name":"warm","out":"warm.png"}
```

Use the returned operation list as the first part of the next edit. This Python snippet shows how to compose and submit the request inside `WORK` when CutForge is installed. It reads the capture response from `capture`, the CLI's `result` object or the value returned by `execute`.

```python
from pathlib import Path
from cutforge.commands import execute
request = {
    "command": "edit", "project": "grade.json", "out": "both.json",
    "operations": capture["operations"] + [
        {"op": "set", "id": "b", "values": {
            "effects": [{"op": "gallery", "grade": "warm", "mix": 0.8}]
        }}
    ]
}
execute(Path.cwd(), request)
```

The still is an 8-bit display PNG of the composite. The named grade holds the selected clip's node data, including its references to external assets. Keep those files with the project. Look up the saved stack at `result.project.gallery.warm.effects`. Group and timeline operations remain separate from that stack. Missing references and recursive gallery references are rejected.

Each line below is a separate request. The final undo removes the application on b, retaining the gallery entry. Undoing two operations would also remove the registration. Neither undo deletes the PNG.

```jsonl
{"command":"read","project":"both.json"}
{"command":"dry_run","project":"both.json"}
{"command":"scopes","project":"both.json","at":"00:00:00:07"}
{"command":"submit","project":"both.json","out":"both.mov"}
{"command":"archive","project":"both.json","out":"archive"}
{"command":"undo","project":"both.json","count":1,"out":"registered.json"}
```

Check `valid` in the dry run and inspect the decoded delivery manifest. Archive writes verified AP0 float32 OpenEXR frames and a manifest from original media. It requires active ACES management and proxy mode off.

## Graph order and controls

An effects array runs in order. The layer sequence is input transform, group `pre`, clip effects, group `post` and geometric placement. Timeline effects run after compositing and before the output transform. The following edit adds a group and a timeline stack. The `configure` operation replaces each named top-level value in full. Read existing groups before changing them.

```json
{
  "command":"edit","project":"both.json","out":"graph.json",
  "operations":[
    {"op":"configure","values":{
      "groups":{"cast":{
        "pre":[{"op":"hdr_wheels","highlight":{"master":-0.2}}],
        "post":[{"op":"warper","points":[
          {"hue":12,"saturation":0.6,"radius":0.3,"delta_hue":3,"delta_sat":-0.02}
        ]}]
      }},
      "effects":[
        {"op":"parallel","branches":[
          {"nodes":[{"op":"grade","exposure":0.1}],"mix":0.4},
          {"nodes":[{"op":"curves","hue_vs_hue":[[0,2],[90,0],[270,0]]}],"mix":0.6}
        ]},
        {"op":"layer","branches":[
          {"nodes":[{"op":"wheels","gamma":{"master":0.02}}],"mix":0.5},
          {"nodes":[{"op":"log_wheels","shadows":{"master":0.1}}],"mix":0.2}
        ]},
        {"op":"outside","mask":{"shape":"ellipse","width":0.7,"height":0.7,"feather":0.2},
         "nodes":[{"op":"serial","nodes":[{"op":"grade","exposure":-0.15}]}]}
      ]
    }},
    {"op":"set","id":"a","values":{"group":"cast"}},
    {"op":"set","id":"b","values":{"group":"cast"}}
  ]
}
```

```json
{"command":"frame","project":"graph.json","at":4,"out":"graph.png"}
```

| Control | Evaluation |
| --- | --- |
| `serial` | Each child consumes the previous result. A node's `mix` blends the stack with its input. |
| `parallel` | Every branch reads the same input. Add weighted branch changes and divide that change by the greater of one or total weight at each pixel. |
| `layer` | Compute each branch from the same input, then composite in list order by its effective weight. A final opaque branch covers previous ones. |
| `outside` | Invert the product of this node's own qualifier and window, then apply its mix. Specify at least one selector. |
| `qualifier` | Hue and width are degrees. HSV is the default. Select HSL with `model`. `luma` uses AP1 coefficients under ACES and Rec.709 weights otherwise. `lightness` uses the midpoint of maximum and minimum RGB. |
| `mask` | Rectangle or ellipse with normalized position and size, rotation in degrees, feather and optional inversion. Position and shape parameters accept frame keys. |
| `wheels` and `log_wheels` | Lift, gamma and gain or shadow, midtone and highlight wheels. See [wheel controls](wheels.md). |
| `hdr_wheels` | `global` plus `black`, `dark`, `shadow`, `light`, `highlight` and `specular`. Their centers lie at −8, −4, −1, +1, +4 and +8 stops relative to 0.18. Neighbor weights interpolate smoothly. Each accepts `master` in stops, `hue` in degrees, `strength` and `saturation`. |
| `curves` | Master, then channel curves use shape-preserving cubic interpolation and extrapolate endpoint tangents. Hue controls interpolate periodically in degrees. `hue_vs_hue` supplies hue offsets and `hue_vs_sat` supplies saturation multipliers. |
| `warper` | Up to 64 controls in a hue/saturation disk. Each shifts hue by degrees and saturation by an additive amount with smooth radial falloff. The value channel stays fixed. |

Graph branches can carry `mask`, `qualifier` and `mix`. Each mixer supports up to 64 branches. Graph nesting is limited to 16 levels. The graph is a tree of explicit branches with reusable named grades. It has no arbitrary routing or feedback cycles.

## Color management boundaries

| Project version | Pinned built-in OCIO Studio config | Default grading |
| --- | --- | --- |
| `1.3`, also the legacy default | `studio-config-v2.2.0_aces-v1.3_ocio-v2.4` | ACEScg |
| `2.0` | `studio-config-v4.0.0_aces-v2.0_ocio-v2.5` | ACEScct |

Use string versions. The engine checks the config and version together. Only these built-in configurations are supported. Choose the input transform from the source's actual encoding. ACEScg is the linear working space. `grade`, primary `wheels`, `curves`, `warper` and `cdl` default to the configured grading space. Exposure acts in linear light before log grading. Masks and qualifiers evaluate the incoming working signal. HDR and log wheels operate on working values. For physically meaningful stop ranges use a managed linear project.

The ACES 2.0 output keys `rec709` and `srgb` use the 100-nit Rec.709 view with the corresponding display encoding. `p3-d65` uses the 100-nit P3 D65 view. `pq1000` uses the 1000-nit Rec.2020 view and `hlg1000` the 1000-nit P3 D65 view on the Rec.2100-HLG display. The older `p3-dci` view is available only with ACES 1.3. A display view alone establishes neither mastering metadata nor codec compatibility. Use the matching [delivery profile](delivery.md).

For a declared LUT choose `working`, `ACEScg`, `ACEScct` or `ACES2065-1`. The engine transforms to that space before lookup and back afterward. The cube must expect and return that same space. Choose `tetrahedral` or `trilinear` explicitly and match `size` to the file's 33³ or 65³ grid. Input coordinates are limited to the table's declared domain. The output floats retain excursions. Legacy LUTs without `space` or `size` use working values, support older grid sizes and default to tetrahedral interpolation. An arbitrary camera-log-to-display LUT cannot stand in for the separate input and output processors.

Run `python3 -m unittest discover -s tests -p test_graph.py -v` from the source root. The fixtures include both cube sizes, a non-identity 33³ ACEScct table evaluated with both interpolators, independent OCIO CPU comparisons, ten-number CDL, graph order, gallery cycles, hue controls, HDR zones and outside masks.
