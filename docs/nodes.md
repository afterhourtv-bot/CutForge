# Serial color nodes

An effects list is evaluated top to bottom. A layer grade runs before its spatial warp. The project grade runs on the composite. Each node reads the previous output, with an optional unique name, boolean enabled, animated mix, source-space mask and qualifier. Bypassing a node retains its parameters. This is a serial stack, without parallel graph routing.

```json
[
  {"op":"wheels","name":"balance","gamma":{"hue":34,"strength":0.035}},
  {"op":"log_wheels","name":"toe","shadows":{"master":-0.25}},
  {"op":"curves","name":"density","master":[[0,0],[0.18,0.165],[0.7,0.76],[1,1]]},
  {"op":"grade","name":"red","saturation":0.85,"qualifier":{"hue":5,"width":30,"feather":10,"saturation":[0.2,1]}},
  {"op":"halation","name":"backscatter","threshold":0.65,"radius":9,"amount":0.15},
  {"op":"bloom","name":"lens","radius":16,"amount":0.08},
  {"op":"grain","name":"stock","amount":0.006,"size":1.1,"seed":86}
]
```

Pass the following operation to the existing edit command. Omit copy_from to edit a stack in place. If specifying order, list every node exactly once.

```json
{"op":"set","id":"b","values":{"effects":{"copy_from":"a","order":["balance","toe","density","red","lens","backscatter","stock"],"disable":["stock"]}}}
```

Channel curves use monotone cubic Hermite interpolation with linear endpoint extensions. The master curve precedes red, green and blue. A qualifier measures hue in degrees around a center using full angular width and an outer feather. A colorless pixel has no hue. Saturation uses HSV. Luma is AP1 Y in ACEScg or weighted Rec.709 components otherwise. The optional softness controls the width of saturation and luma rolloff. The product of the selection, node mask and mix determines the strength. Use invert on the qualifier to reverse it.

See [wheels](wheels.md) and [film effects](film.md).
