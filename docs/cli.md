# Comandos para agentes

Usa una carpeta de trabajo existente. Las rutas se interpretan desde `--root`. Dentro de un proyecto, los recursos se resuelven desde la carpeta de su JSON. Las salidas deben ser nuevas. Las revisiones del montaje se guardan junto al original para mantener las mismas referencias.

```sh
python3 -m cutforge run --root ./myjob '{"command":"list"}'
python3 -m cutforge run --root ./myjob '{"command":"init","path":"toma.mp4","out":"v1.json"}'
python3 -m cutforge run --root ./myjob '{"command":"validate","project":"v1.json"}'
python3 -m cutforge run --root ./myjob '{"command":"review","project":"v1.json","at":12,"out":"revision.jpg"}'
python3 -m cutforge run --root ./myjob '{"command":"edit","project":"v1.json","operations":[{"op":"split","id":"v1","at":12,"right_id":"v2"}],"out":"v2.json"}'
python3 -m cutforge run --root ./myjob '{"command":"render","project":"v2.json","out":"final.mp4"}'
```

Este ejemplo presupone una toma de al menos 13 cuadros. Si omites el argumento JSON, `run` lee la entrada estándar. La respuesta de éxito lleva `ok: true` y `result`. Un error de comando produce `ok: false`, `error` y código de salida 1.

| command | Campos obligatorios | Opcionales y resultado |
| --- | --- | --- |
| `health` | Ninguno | Versión y lista de comandos. |
| `list` | Ninguno | Archivos compatibles bajo la raíz. Omite enlaces y nombres ocultos. |
| `inspect` | `path` | Pistas, códecs y propiedades del medio. |
| `init` | `path, out` | Crea un montaje a partir de una toma o foto. Añade audio si la toma lo incluye. |
| `create` | `data, out` | Valida y guarda un [proyecto completo](engine.md) recibido en `data`. |
| `validate` | `project` | Resolución, fps, longitud y resumen de capas y audio. |
| `frame`, `review` | `project` | `at` empieza en cero. `review` reúne hasta dos cuadros a cada lado. Con `out` guarda PNG o JPEG. Sin él devuelve `image` en PNG como URL de datos. |
| `edit` | `project, operations, out` | Aplica [operaciones de montaje](edit.md), valida la copia y la guarda. |
| `render` | `project, out` | MP4, MOV o secuencia XYZ según [el perfil del proyecto](delivery.md). |
| `scene` | `path, out` | Convierte la [escena 3D](scene.md) en una carpeta nueva de PNG. |
| `analyze`, `stabilize` | `path` | `start, duration`. Aceptan respectivamente `step` y `radius`. |
| `track` | `path, box` | `start, duration`. Caja en píxeles. Consulta [visión](vision.md). |

## MCP por entrada y salida estándar

Con la dependencia opcional instalada mediante `python3 -m pip install '.[mcp]'`, configura el cliente para lanzar `python3 -m cutforge mcp --root /ruta/absoluta/myjob`. El agente invoca la herramienta `cutforge` con un objeto como `{"data":{"command":"review","project":"v1.json","at":12}}`. Recibe texto JSON y, para previsualizaciones sin destino, una imagen PNG nativa. El proceso mantiene la raíz fijada durante la sesión y no abre puertos. Chrome usa el [puente local](bridge.md) por separado.
