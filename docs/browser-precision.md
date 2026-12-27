# Precisión del editor de navegador

El editor abre archivos locales. Las instrucciones son el mismo arreglo de operaciones en la pestaña **Agente**. Cada rango usa el inicio incluido y el final excluido. Los efectos conservan sus posiciones en el tiempo final del montaje. Para aplicar un tratamiento a un plano, indica su rango de salida.

## 1. Recorrido de imagen

El decodificador pide los planos visibles a WebCodecs con `VideoFrame.copyTo()`. Admite I420, I422 e I444 de 8, 10 y 12 bits y NV12 de 8 bits en SDR con matriz declarada BT.709 o BT.601 y rango conocido. La lectura respeta los desplazamientos y las distancias entre filas, usa la muestra de croma compartida por cada bloque y aplica la rotación del contenedor. La indicación `I420P10 → F32` confirma qué entregó el decodificador. La profundidad original de un archivo puede superar la que expone el navegador.

El recorrido de precisión procesa RGB y alfa en Float32Array. Normaliza el rango YUV, conserva valores negativos y superiores a uno, remuestrea el movimiento mediante interpolación bilineal y usa Rust/WASM por franjas para el color. Mantiene en float32 el resultado entre correcciones. Los títulos y la geometría se rasterizan sobre una superficie aparte. Se solicita Canvas de 16 bits flotantes y se admite el respaldo de 8 bits para esa superficie. La composición sobre la imagen base usa float32.

**Límites de navegador.** El indicador `Canvas → F32` señala el recorrido de compatibilidad. Puede producirse con un decodificador opaco, metadatos incompletos, HDR, superficies incompatibles o búsqueda por tiempo. La conversión de plataforma puede limitar esa entrada a 8 bits. La vista final, el PNG y las entradas de los codificadores del navegador se empaquetan como RGBA8. El procesamiento interno no recupera precisión perdida antes de la conversión. La gestión ACES, las entradas EXR y las entregas de alta profundidad corresponden al motor de escritorio. El editor de navegador trabaja sobre señal SDR y no debe usarse para validar un máster HDR.

### LUT y CDL por plano

Con un montaje activo, selecciona un rango y usa **Abrir** con un archivo `.cube`. La receta guarda su texto, sin depender de su ruta original. También puedes incluir directamente el texto en `grade.lut`. Se admiten tablas 3D de 2 a 65 puntos por eje con el rojo como canal más rápido, interpolación trilineal, `DOMAIN_MIN` y `DOMAIN_MAX`. El rango de coordenadas de entrada se limita al dominio de la tabla. La salida puede superar uno. No se aceptan LUT 1D, híbridas ni archivos superiores a 32 MiB.

```json
[
  {
    "op": "grade", "start": 0, "end": 48,
    "cdl": {
      "style": "no_clamp",
      "slope": [1.02, 1, 0.98],
      "offset": [0.01, 0, 0],
      "power": [1, 1.03, 1],
      "saturation": 0.94
    }
  }
]
```

La CDL usa por defecto `v1.2`, que recorta antes de potencia y después de saturación. `no_clamp` conserva bases negativas y altas luces. Para cada `grade`, el orden es corrección primaria, ruedas, curvas, CDL, LUT, halación y bloom. Para elegir otro orden, separa las operaciones.

## 2. Correcciones secundarias

```json
[
  {
    "op": "grade", "start": 0, "end": 72, "enabled": true,
    "qualifier": {"hue": 29, "width": 40, "feather": 9, "saturation": [0.21, 1], "luma": [0.1, 1], "softness": 0.05},
    "wheels": {"gamma": {"hue": 32, "strength": 0.06, "master": 0.05}},
    "log_wheels": {"shadows": {"hue": 218, "strength": 0.08}, "low": -2, "high": 2, "softness": 1},
    "curves": {"master": [[0, 0], [0.5, 0.54], [1, 1]]}
  },
  {
    "op": "grade",
    "halation": {"radius": 7, "threshold": 0.67, "knee": 0.2, "amount": 0.24},
    "bloom": {"radius": 14, "threshold": 0.78, "knee": 0.25, "amount": 0.13}
  }
]
```

- `enabled: false` omite una corrección sin borrarla. El selector usa tono circular y saturación HSV más luma Rec.709 de la entrada a la operación. La anchura de tono es total y se mide en grados. `invert` invierte el selector.
- `wheels` acepta `lift`, `gamma` y `gain`. `log_wheels` acepta `shadows`, `mids` y `highlights`. Los umbrales logarítmicos usan pasos relativos a 0.18. Las ruedas cromáticas preservan la luma ponderada de la corrección neutral.
- `curves` admite `master`, `red`, `green` y `blue` con 2 a 256 puntos crecientes en X. Los extremos prolongan la pendiente de la curva. El interior usa interpolación cúbica de Hermite.
- La halación y el bloom usan una aproximación de luz lineal con potencia 2.4 de signo conservado. La halación varía la difusión según el canal. El bloom redistribuye las altas luces con tres radios. Ambos requieren memoria adicional y pueden reducir los cuadros por segundo de la previsualización.

## 3. Instrumentos antes de cuantizar

```json
[{"op":"grade","scopes":true}]
```

En **Agente**, la guía muestra la medición de la vista previa. La forma de onda, el histograma y el vectorscopio se dibujan a escala. El cálculo usa todos los píxeles del cuadro final de la vista previa, incluyendo los efectos posteriores a esa operación. La exportación omite estos dibujos.

Los agentes que usan el módulo pueden llamar a `core.scopes(image)` o consultar `document.getElementById('screen').cutforgeScopes` cuando el cuadro ya se haya pintado. La imagen de medición es RGBA float32. Para leerla antes de cuantizar está también `core.setScopeReader(fn)`. El receptor debe tratar los datos como solo lectura y devolver el control de inmediato.

- `histogram.r`, `.g`, `.b` e `.y` contienen 1024 conteos por canal.
- `waveform[row * width + x]` cuenta muestras Y′ en la columna X, con 0 en negro y 1023 en blanco.
- `vectorscope[v * 513 + u]` cuantiza Cb y Cr entre −0.5 y 0.5. El centro es [256, 256].
- `falseColor.bands` contiene un índice por píxel. `palette` y `counts` exponen los colores y sus totales. Los cortes son 0, 5, 18, 40, 55, 75, 95 y 100 %. El 100 % exacto pertenece a la franja naranja. El rojo señala valores superiores.
- Los extremos y los conteos fuera de rango se conservan en `low`, `high`, `below` y `above` por R, G, B e Y′. Las escalas se refieren a la señal Rec.709, sin estimación de nits.

## 4. Sincronía y edición de sonido

```json
[
  {"op":"delete","start":"00:00:02:00","end":"00:00:03:00","audioOffset":-4},
  {"op":"freeze","start":72,"end":84},
  {"op":"replace","start":90,"end":91,"in":13}
]
```

Los campos `start`, `end`, `at`, `source` e `in` admiten índices y códigos de tiempo. En sustituciones, `in` indica el cuadro original. En las demás operaciones de rango equivale al inicio. El formato `HH:MM:SS:FF` usa etiquetas nominales. El separador `;` antes del último campo activa drop-frame para 30000/1001 o 60000/1001. Se rechazan etiquetas omitidas. La vista rápida sigue siendo silenciosa. Revisa la mezcla en el archivo exportado.

Congelar o sustituir imágenes conserva el audio subyacente. La inversión cambia el orden de las muestras individuales. Duplicar, cortar o conservar mueve también el intervalo de sonido. `delete.audioOffset` adelanta el corte de audio si es negativo y lo atrasa si es positivo. Se requiere suficiente material en ambos lados. El cambio de velocidad remuestrea por sinc con ventana y cambia el tono. La exportación mezcla dos canales de 48 kHz, sujeta a la decodificación de audio del navegador.

## Verificación

Desde el proyecto ejecuta `cargo test --offline --manifest-path core/Cargo.toml` y `node tests/native.mjs` con Node 20 o posterior. La prueba de navegador en Node usa planos YUV y PCM sintéticos junto con el módulo WASM real. Comprueba recuperación de altas luces, 1024 y 4096 niveles distintos en las rampas, paso final a 256 niveles, movimiento, composición, correcciones, instrumentos, etiquetas DF y PCM estéreo. Los ensayos no certifican un códec por hardware, un navegador móvil concreto ni reproducción a velocidad de cine.

Referencia de formatos y planos en [WebCodecs, sección VideoPixelFormat](https://www.w3.org/TR/webcodecs/#enumdef-videopixelformat).
