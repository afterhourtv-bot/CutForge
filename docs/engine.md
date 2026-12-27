# Composición por fotogramas

Este proyecto autónomo dura 72 cuadros. El fondo permanece fijo mientras el título entra y se desvanece. El grano final usa una semilla reproducible por cuadro. Guarda el JSON en una carpeta de proyecto o pásalo como `data` a `create`.

```json
{
  "version": 1, "width": 1280, "height": 720, "fps": "24000/1001", "frames": 72,
  "assets": {},
  "layers": [
    {"id":"bg","solid":"#121418","duration":72},
    {"id":"title","text":"UMBRA","color":"#ffc884","size":84,"tracking":16,
     "start":0,"duration":72,"ease":"smooth","y":[[0,0.55],[36,0.5]],
     "opacity":[[0,0],[16,1],[50,1],[71,0]],
     "effects":[{"op":"glow","threshold":0.54,"radius":4,"amount":0.18}]}
  ],
  "effects": [{"op":"grain","amount":0.007}]
}
```

## Capas y tiempo

Las capas se apilan de abajo arriba. Cada una incluye un ID, una duración en fotogramas y uno de los cuatro contenidos siguientes. `start` vale cero por defecto. La frecuencia admite enteros o fracciones de 1 a 240 fps. Ancho y alto deben ser pares.

| Contenido | Uso |
| --- | --- |
| `source` | Clave del mapa `assets` con ruta relativa de video, imagen o carpeta de secuencia. `fit` admite `cover`, `contain` y `native`. El recorte de croma usa `key` con `color`, `tolerance` y `softness`. |
| `solid` | Color hexadecimal RGB. `width` y `height` opcionales en píxeles. |
| `text` | Texto, `color`, `size`, `tracking` y clave de recurso `font` para TTF, TTC u OTF. Para repetir un resultado en otra máquina, incluye la misma fuente autorizada. |
| `comp` | Lista de capas u [objeto con video y audio](timecode.md), hasta ocho niveles. Cada grupo tiene reloj e identificadores propios. El corte del grupo limita su visibilidad y conserva las animaciones internas. |

`x` e `y` sitúan el centro con coordenadas normalizadas. `scale` multiplica el tamaño, `rotation` gira en grados y `opacity` va de 0 a 1. Cada control admite un número o pares ordenados `[fotograma_local, valor]`. `ease` puede ser `linear`, `smooth` o `hold` para mantener valores hasta la clave siguiente. `blend` admite `normal`, `add`, `screen`, `multiply`, `overlay` y `difference`.

`offset` suma fotogramas al reloj local antes de animar. `hold` fija ese reloj a un entero para congelar una capa completa, incluidos sus efectos, máscara e hijos. Para video, el fotograma leído es `in + floor(reloj × speed × fps_fuente / fps_proyecto)`. `speed` es constante, admite sentido inverso y no interpola imágenes. Se rechazan lecturas fuera de la fuente. Consulta [montaje](edit.md) y [audio](audio.md).

## Máscaras y color

Una máscara de capa actúa sobre el encuadre después de transformar la imagen. Una máscara de efecto actúa en el espacio de ese efecto. `shape` admite `ellipse` y `rect`. `width`, `height`, `x` e `y` se normalizan por eje. Se pueden animar, al igual que `rotation` y el suavizado `feather`. `invert` es booleano.

```json
{
  "op": "grade", "exposure": 0.35, "warmth": 0.12, "mix": 0.7,
  "mask": {"shape":"ellipse","width":0.4,"height":0.68,"feather":0.6,
           "x":[[0,0.32],[48,0.55]],"y":0.48}
}
```

Los nodos de `effects` se aplican en orden. En una capa preceden a la transformación. Los del proyecto se aplican a la composición final. Todos admiten `mix` de 0 a 1.

- `grade` acepta exposición, contraste y saturación mediante `exposure`, `contrast` y `saturation`. También acepta `warmth`, `tint`, `lift`, `gamma`, `gain`, `shadows` y `highlights`.
- `lut` usa `asset` para una LUT 3D .cube. La interpolación predeterminada es tetraédrica y también admite `trilinear`.
- `cdl` acepta parámetros de pendiente, desplazamiento, potencia y saturación, o una referencia a un archivo .cc, .ccc o .cdl local.
- `blur` usa `radius`. `glow` añade `threshold` y `amount`. `sharpen` usa `radius` y `amount`. `vignette` y `grain` usan `amount`. `pixelate` usa `block`.

## Precisión y entrega

La entrada conserva los valores originales hasta la transformación de color. FFmpeg entrega planos con la profundidad nativa de la fuente. El motor normaliza las muestras en RGBA de 32 bits flotantes antes de aplicar el transformador de entrada. El recorrido de video y EXR de escritorio evita la conversión intermedia a RGB de 8 bits. Los canales RGB parten de alfa recto. La composición premultiplica el alfa durante las transformaciones. Prepara las fuentes con alfa recto para evitar una segunda premultiplicación.

- **Video.** Los canales RGB enteros de rango completo se dividen entre el código máximo. En rango limitado, el negro y el blanco de 10 bits se sitúan en 64 y 940. En Y′CbCr de 10 bits, los canales de diferencia de color usan centro 512 y amplitud total de 896 códigos en rango limitado. Las demás profundidades ajustan esos niveles por escala binaria. Se preservan valores por debajo de cero y por encima de uno. El alfa se trata siempre como rango completo.
- **Matriz y muestreo.** La lectura utiliza la matriz declarada, entre ellas BT.709 y BT.2020 de luminancia no constante. Sin etiqueta de matriz YUV, se usa BT.709 desde 1280 píxeles de ancho o más de 576 de alto y SMPTE 170M en el resto. Sin etiqueta de rango se presupone rango limitado para YUV convencional y completo para RGB y formatos YUV JPEG. La ampliación de croma es bilineal según la ubicación indicada. Puede diferir de otro decodificador que utilice otro filtro. Los ensayos de 4:4:4 comparan contra referencia de doble precisión con tolerancia absoluta de 0.0000003.
- **EXR e imágenes.** Los planos EXR pasan a RGB o RGBA float32 lineal, sin comprimir luces ni recortar componentes negativos. Las secuencias deben contener imágenes contiguas desde `000000.exr` o `000000.png`, sin enlaces ni mezcla de formatos. Usan la frecuencia del proyecto. También se admiten imágenes enteras de 8 y 16 bits.
- **Índices.** La lectura secuencial mantiene abierto un decodificador. Para retrocesos fuera de caché vuelve a decodificar por ordinal de fotograma. Esto conserva el índice aunque haya imágenes B y puede ralentizar la reproducción inversa de tomas largas. Las rotaciones de video se aplican en múltiplos de 90°. Para material de frecuencia variable, el montaje calcula los tiempos con la frecuencia media. Convierte primero a frecuencia constante si necesitas cortes exactos por tiempo.
- **Metadatos.** `inspect` conserva las etiquetas presentes de rango, matriz, primarias, transferencia y código de tiempo. También recoge la información estática de luminancia de masterización y MaxCLL/MaxFALL cuando el contenedor o el primer cuadro la proporcionan. No analiza los cambios dinámicos de esas etiquetas a lo largo del material.

Con `color.mode` en `aces`, los efectos trabajan en ACEScg y la vista de salida se aplica una sola vez al resultado compuesto. Configura el espacio de entrada de cada fuente. Los metadatos de video por sí solos no identifican la curva de cámara. Sin `color`, se mantiene el comportamiento de señal de los proyectos anteriores. Consulta [gestión del color](precision.md).

La rasterización de texto de escritorio y los PNG producidos por el renderizador 3D se originan a 8 bits por canal. Su composición posterior en float32 conserva la precisión de las demás capas. La previsualización de cuadros de 8 bits queda fuera del render del máster. Por defecto MP4 usa H.264 4:2:0 y AAC. Por defecto MOV usa ProRes 422 HQ de 10 bits y PCM de 24 bits. Solo se añade sonido cuando existen pistas de audio. El motor verifica el número de cuadros, resolución, fps y, cuando corresponde, duración y niveles del audio antes de guardar el resultado en un nombre nuevo.

Para HEVC Main 10, DNxHR HQX, HDR10 y secuencias XYZ consulta [entrega](delivery.md).
