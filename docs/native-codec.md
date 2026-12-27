# Edición en el navegador

El editor usa HTML, JavaScript, WebAssembly y los códecs del equipo. El archivo autónomo incorpora los módulos, WASM y la demostración. La versión web los carga desde su propia carpeta y prepara la caché del navegador. Los videos seleccionados se procesan localmente.

Este ejemplo para un módulo JavaScript junto a los archivos de la extensión aplica la rotación de un objeto 3D a un montaje de hasta 72 cuadros. La función de dibujo de ejemplo muestra la ruta Canvas. El editor integrado añade el procesamiento en float descrito en [Precisión del navegador](browser-precision.md).

```js
import {boot} from "./native-core.js"
import {openClip, exportCut} from "./native-codec.js"
import {draw3d} from "./native-space.js"

const engine = await boot(await (await fetch("./core.wasm")).arrayBuffer())
const clip = await openClip(file)
const {order} = engine.plan(clip.frames, [
  {op:"trim", start:0, end:Math.min(72,clip.frames)}
], clip.fps)
const canvas = document.createElement("canvas")
canvas.width = clip.width
canvas.height = clip.height
const ctx = canvas.getContext("2d")
try {
  const blob = await exportCut(clip, order, (bitmap, outputIndex, sourceIndex) => {
    ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height)
    draw3d(ctx, {shape:"ring", x:.5, y:.5, size:.42, turns:1,
                 color:"#ffbc5b", wire:false}, outputIndex / Math.max(1, order.length - 1))
    return canvas
  })
  console.log(blob.type, blob.size)
} finally {
  clip.close()
}
```

## Entrada y montaje

- `openClip(file)` admite MP4 y MOV locales sin fragmentación, video H.264 o HEVC según el navegador y pistas de audio que Web Audio pueda decodificar. Se usa la primera pista de video. El sonido lo entrega el decodificador de Web Audio y la mezcla conserva hasta dos canales. Se admite una sola descripción de muestra, tabla de tamaños `stsz` y orientación en múltiplos de 90°. Las ediciones temporales complejas del contenedor, las pistas con inicios desplazados y HDR quedan fuera de esta versión.
- `clip.frame(i)` devuelve una superficie que el llamador debe cerrar con `close()`. Es un ImageBitmap o, para reproductores sin compatibilidad directa, un canvas. Los índices empiezan en cero. En `exportCut`, el motor cierra automáticamente cada bitmap después de ejecutar `draw`. El canvas devuelto debe mantener sus dimensiones.
- `clip.precision` vale `sample` cuando WebCodecs decodifica desde un cuadro clave y restablece el orden de presentación con marcas de tiempo. En `seek`, el reproductor HTML busca dentro del intervalo del cuadro. En ese modo la precisión depende del navegador. Si un perfil anunciado como compatible falla al abrir su primer cuadro, se intenta el reproductor HTML. El decodificador no cambia en medio del mismo clip.
- `joinClips([a,b])` crea una secuencia virtual con dimensiones iguales y diferencia menor a 0,05 fps. Usa índices consecutivos, conserva las pistas de sonido disponibles y rellena las partes mudas con silencio. Cerrar la secuencia deja abiertos los originales.
- Usa directamente `engine.plan(clip.frames, operaciones, clip.fps).order` para conservar el montaje de sonido. Las sustituciones y congelados mantienen el audio subyacente. Invertir cambia también el orden de las muestras individuales. La velocidad usa remuestreo con sinc y modifica el tono. Un `delete` admite `audioOffset` en cuadros para adelantar o retrasar el corte de audio.
- El arreglo de imágenes lleva un mapa de audio no enumerable. Si fabricas un arreglo de índices, lo copias con `slice()` o serializas únicamente `order`, ese mapa falta. En esa ruta de compatibilidad se sigue el intervalo de audio de cada índice. Guarda la receta de operaciones y recompílala al abrir el montaje.

## Exportación y límites

- La ruta principal usa WebCodecs para codificar VP8 y Opus estéreo a 48 kHz dentro de un WebM con índice. Se comprueba la cantidad de cuadros de salida. Una pista de audio ilegible interrumpe la exportación para evitar una copia muda.
- Si falta un codificador, se intenta grabación en tiempo real con MediaRecorder, captureStream y Web Audio. La pestaña debe permanecer activa. Puede haber variaciones de duración, cuadros repetidos o perdidos. La grabación se cancela al acumular un retraso de más de 250 ms. El tipo real del Blob determina si la extensión es WEBM o MP4.
- Cada archivo debe pesar menos de 512 MiB y tener entre 1 y 240 fps. El selector permite un conjunto de hasta 512 MiB. La capacidad del motor está limitada a 4096 × 2160 píxeles por cuadro y 500 operaciones en la receta. La mezcla del navegador admite hasta 30 minutos. El material comprimido, el sonido decodificado y el resultado usan memoria local. En móviles conviene usar tomas cortas a 720p. El soporte depende del dispositivo y del navegador.
- `draw3d` proyecta tres mallas reales (`prism`, `orb`, `ring`) con cámara en perspectiva, descarte de caras traseras y orden por profundidad media. Los reflejos se calculan sobre cada cara. `size` es la fracción del lado menor, `x` e `y` son coordenadas normalizadas y `progress` va de 0 a 1. El modo `wire` conserva las aristas visibles. El orden de caras es aproximado y carece de búfer de profundidad por píxel.

La prueba `tests/test_native_codec.py` genera material de calibración local con FFmpeg. Compara las posiciones, tamaños y marcas de presentación H.264 con ffprobe y los datos decodificados del WebM con los flujos VP8 y Opus originales. Esta prueba se ejecuta en Node y no acredita compatibilidad en teléfonos.

## Paquetes y pruebas

- `python3 tools/standalone.py CutForge.html` crea un HTML completamente integrado. Se requiere un navegador que ejecute módulos y WebAssembly locales.
- `python3 tools/pwa.py web` crea una carpeta para alojamiento estático HTTPS. La caché incluye únicamente los recursos de la aplicación y la demostración opcional. La versión cambia con el contenido. Cada subcarpeta conserva su propio ámbito. Los proyectos y los resultados deben guardarse por separado.
- `python3 -m unittest discover -s tests -p 'test_browser_packaging.py'` comprueba los archivos generados. Con Node 20 o superior ejecuta el HTML empaquetado con un DOM y superficies de prueba, WASM y la tabla MP4 reales. Simula la instalación y lectura de la caché, la navegación sin red y las respuestas parciales a solicitudes de bytes. No instala ni controla navegadores.
