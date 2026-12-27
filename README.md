# CutForge

**Agent engine 0.8.0.dev1** · [Graph AUI and 20 verification cases](docs/frontier.md) · [Audit of the six earlier stages](docs/elite-audit.md) · [Open-source Dolby Vision layer and verification](docs/dovi.md) · [Setup, JSON operations, measured limitations and reproducible export proofs](docs/elite.md). This development checkpoint extends the Python AUI. The browser files in this archive remain at the recovered 0.2.0 baseline. Keep newer browser installations separate.

Editor de video para agentes. Trabaja por fotogramas con archivos, recetas de edición y efectos calculados. No necesita generar imágenes, voces ni video con IA. Incluye una demo original de diez segundos, **Umbra**, con tres escenas 3D y cinco pistas de efectos sonoros.

## Empezar en el navegador

La app web se ejecuta en el dispositivo que abre el proyecto. Se puede instalar desde un sitio HTTPS en navegadores compatibles. En iPhone, abre el sitio en Safari y busca **Compartir → Añadir a pantalla de inicio**. En Android busca **Instalar aplicación** en el menú del navegador. La primera carga descarga el editor, WASM y la demo. El servicio de caché no guarda el material privado del usuario. La disponibilidad de códecs y los límites de memoria dependen del dispositivo.

Abre la pestaña **Agente**. Esta receta conserva los primeros dos segundos de la demo, congela seis cuadros y baja la saturación. Puedes pedirle a un asistente que devuelva el arreglo JSON. Para operar directamente en el navegador necesita acceso a esa pestaña y a los archivos que le autorices.

```json
[
  {"op":"trim","start":0,"end":48},
  {"op":"freeze","start":24,"end":30},
  {"op":"grade","saturation":0.85,"contrast":[1,1.08],"scopes":true}
]
```

Los índices comienzan en cero. El final del rango está excluido. **Aplicar** sustituye la receta actual. La vista rápida es silenciosa. Revisa el audio en la exportación. También están disponibles el [HTML independiente y la extensión Chromium](extension/README.md). El motor de navegador usa Rust compilado a WebAssembly y JavaScript. Consulta [compatibilidad de medios](docs/native-codec.md) y [precisión del navegador](docs/browser-precision.md).

## Elegir el entorno

| Función | App web sin servidor | Motor para agentes |
| --- | --- | --- |
| Corte | Ordenar, recortar, congelar, invertir, sustituir cuadros y cortes J/L | Capas, composiciones anidadas, códigos de tiempo y cortes independientes de video y audio |
| Color | RGB float32 cuando WebCodecs expone planos compatibles, respaldo Canvas, correcciones por rango | Video y EXR a float32, ACES 1.3 con OCIO 2.4, LUT, CDL, nodos por clip |
| Señal | Medición del cuadro procesado en SDR | Forma de onda, vectorescopio, histograma y falso color tras la vista de salida |
| Sonido | Edición y mezcla estéreo según soporte del navegador | PCM 48 kHz, medidores por pista, objetivos de sonoridad, comprobación posterior |
| Entrega | WebM o grabación compatible, salida de 8 bits | H.264, ProRes 422 HQ, DNxHR HQX, HEVC Main 10, HDR10 estático y TIFF XYZ de 12 bits |

Las entregas de alta profundidad necesitan un entorno de ejecución con FFmpeg. Puede ser el equipo del agente. El sitio estático no ejecuta Python ni transcodifica en la nube. La extensión admite un puente opcional en el equipo que ejecuta el navegador. No se incluye una integración privada específica de un proveedor de asistentes.

## Usar el motor de agentes

Necesitas Python 3.10 o posterior, FFmpeg y FFprobe en el PATH. Usamos FFmpeg 7.1 para las mediciones. Los códecs dependen de la compilación. La parte de composición y color se ejecuta en Python y NumPy con OpenColorIO. Las [escenas 3D](docs/scene.md) requieren un compilador C++17 y zlib.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install '.[cinema,mcp]'
mkdir trabajo
cp extension/demo.mp4 trabajo/toma.mp4
python3 -m cutforge run --root trabajo '{"command":"init","path":"toma.mp4","out":"v1.json"}'
python3 -m cutforge run --root trabajo '{"command":"edit","project":"v1.json","operations":[{"op":"split","id":"v1","at":72,"right_id":"v2"}],"out":"v2.json"}'
python3 -m cutforge run --root trabajo '{"command":"review","project":"v2.json","at":72,"out":"corte.png"}'
python3 -m cutforge run --root trabajo '{"command":"render","project":"v2.json","out":"master.mov"}'
```

Para un cliente MCP, inicia `python3 -m cutforge mcp --root trabajo` mediante stdio. La herramienta se llama `cutforge` y recibe `{"data":{"command":"list"}}`. Los comandos CLI y MCP comparten el mismo contrato. La pestaña Agente del editor portátil usa su propio arreglo de operaciones. Las salidas requieren nombres nuevos y las referencias de cada montaje se resuelven desde su carpeta. Elige una carpeta exclusiva de trabajo y material de confianza.

- [Comandos](docs/cli.md) · [Cortes](docs/edit.md) · [Capas](docs/engine.md) · [Tiempo y anidado](docs/timecode.md) · [Audio](docs/audio.md)
- [Color y ACES](docs/precision.md) · [Nodos](docs/nodes.md) · [Ruedas](docs/wheels.md) · [Película](docs/film.md) · [Instrumentos](docs/scopes.md)
- [Seguimiento y estabilización](docs/vision.md) · [Escenas 3D](docs/scene.md) · [Entrega](docs/delivery.md) · [HDR10](docs/hdr.md) · [Secuencias XYZ](docs/dcp.md)

## Verificación

La [auditoría de partida](docs/audit.md) compara con la primera compilación local. La [prueba de referencia](docs/proof.md) produce un clip FFV1, fotogramas y matrices de instrumentos con valores esperados calculados aparte. Para reproducirla, usa una carpeta nueva.

```sh
python3 tools/verify_cinema.py mediciones
python3 -m unittest discover -s tests -v
cargo test --offline --manifest-path core/Cargo.toml
node tests/native.mjs
```

El repositorio incluye el módulo WASM compilado. Para regenerarlo usa un Rust con destino wasm32-unknown-unknown. Los ensayos de empaquetado usan Node 20 o superior. Los destinos de salida deben estar libres.

```sh
cargo build --release --target wasm32-unknown-unknown --manifest-path core/Cargo.toml
cp core/target/wasm32-unknown-unknown/release/cutforge_core.wasm extension/core.wasm
python3 tools/standalone.py CutForge.html
python3 tools/pwa.py site
```

El contenido de `site` se aloja como raíz de un sitio estático, incluida una subruta de GitHub Pages. La [guía de instalación](extension/README.md) explica el funcionamiento sin red. Para recrear las fuentes de la demo desde cero ejecuta `python3 tools/umbra.py umbra --scenes`. La versión con ocho nodos de acabado se reproduce con el proyecto de ejemplo en [examples/umbra-cinema.json](examples/umbra-cinema.json) copiado junto a las fuentes generadas.

## Referencias de diseño

El montaje usa rangos y capas. La organización del trabajo toma como referencia [edición de DaVinci Resolve](https://www.blackmagicdesign.com/products/davinciresolve/edit) y [precomposiciones de After Effects](https://helpx.adobe.com/after-effects/using/precomposing-nesting-pre-rendering.html). El color usa la configuración documentada en [OpenColorIO](https://opencolorio.readthedocs.io/) y los [transformadores de ACES](https://docs.acescentral.com/). Los productos de referencia son independientes de CutForge.
