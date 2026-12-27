# Escenas 3D locales

CutForge calcula intersecciones de rayos, sombras y un rebote especular por píxel en CPU. Necesita un compilador C++17 con soporte de hilos y las cabeceras de zlib. En macOS basta con las herramientas de línea de comandos de Xcode. En Debian y Ubuntu sirven `build-essential` y `zlib1g-dev`. Compila su propio código en un directorio temporal en cada ejecución. El JSON nunca contiene programas ni rutas a recursos externos.

## Primera toma

Ejecuta desde el repositorio con un destino nuevo.

```python
from pathlib import Path
import json
from cutforge.scene import render_scene

root = Path.cwd()
spec = json.loads((root / "examples/scene-wide.json").read_text())
# Para un borrador rápido conserva los tiempos y reduce la resolución.
spec.update(width=480, height=270, samples=1)
print(render_scene(spec, root, root / "prueba"))
```

Sin `format` o con `"format":"png"`, el motor conserva la salida anterior. Aplica la curva de tono, codifica en sRGB y añade tramado a la imagen de 8 bits por canal. Los fotogramas se numeran desde `000000.png`. Para guardar esos mismos píxeles en un clip a 24 fps, puedes usar FFV1.

```sh
ffmpeg -n -framerate 24 -i prueba/%06d.png -c:v ffv1 -pix_fmt bgr0 prueba.mkv
```

Cada ejemplo usa 1280 × 720, dos muestras por píxel y 24 fps. El detalle dura 72 fotogramas, el plano a ras del agua 48 y el general 120. Cambiar la duración también requiere mover las claves fuera del nuevo rango.

## Intermedio EXR para etalonaje

Añade `"format":"exr"` al nivel superior del JSON de escena. El comando `scene` se mantiene. Por ejemplo, con el archivo `toma.json` y una carpeta de destino nueva, ejecuta lo siguiente.

```sh
python3 -m cutforge run --root . '{"command":"scene","path":"toma.json","out":"toma"}'
```

Cada archivo desde `000000.exr` contiene RGB lineal con primarias Rec.709 y blanco D65. El trazador escribe directamente valores FLOAT de 32 bits por canal después de la exposición y el bloom. Conserva las luces por encima de 1.0 sin curva de tono, cuantización entera ni tramado. El formato es OpenEXR de una parte, con líneas sin compresión y tres canales de color opacos. Presupuesta unos 100 MB por fotograma UHD de 3840 × 2160, unos 2,4 GB por segundo a 24 fps.

Referencia la carpeta como recurso del proyecto. La secuencia adopta los fps de la línea de tiempo. Para reproducirla a la velocidad original, usa la frecuencia de la toma. Este ejemplo monta los primeros 24 fotogramas con la transformación de entrada de OCIO Studio.

```json
{
  "version": 1, "width": 1280, "height": 720, "fps": 24, "frames": 24,
  "color": {"mode": "aces", "output": "rec709"},
  "assets": {"plano": "toma"},
  "layers": [
    {"id": "v1", "source": "plano", "duration": 24, "input_space": "Linear Rec.709 (sRGB)"}
  ]
}
```

La vista ACES decide cómo se ven las altas luces en la pantalla. La vista y la curva incorporada del PNG pueden producir imágenes distintas. El lector directo comprueba la cabecera completa y la tabla de posiciones. Si otra aplicación conserva la etiqueta de CutForge pero cambia atributos, ventanas, canales o compresión, el motor delega la lectura en FFmpeg, sujeto a los formatos EXR que admita su decodificador.

## Contrato

- Se requieren `width` y `height` entre 2 y 8192, `frames` entre 1 y 100000, `camera` y `objects`. El reloj `fps` admite números de 1 a 240. Por defecto usa 24 fps, `samples` 1 y `threads` 4. Cada muestra adicional incrementa el trabajo por píxel. El coste crece con los píxeles, las muestras, la geometría y las luces.
- La cámara tiene `position`, `target` y `lens` en milímetros sobre un ancho de sensor de 36 mm. Y es vertical y el eje óptico debe tener alguna componente horizontal. Los vectores tienen tres componentes. Las rotaciones se expresan en grados y se aplican primero en X, luego Y y al final Z.
- Cada objeto indica `shape`, `position`, `size`, `rotation` y `color`. Una caja `box` usa ancho, alto y fondo. Una esfera `sphere` toma el primer componente como diámetro. El plano `plane` usa los dos primeros valores como ancho y alto en XY. El anillo `ring` usa diámetro exterior e interior en XY. Todos los componentes de tamaño deben ser positivos, incluidos los ignorados.
- Los colores son RGB lineal. `emission` hace visible una superficie luminosa. Para iluminar objetos se añaden hasta 32 luces puntuales con `position`, `color` y `power` en `lights`. El sombreado admite `roughness` entre 0.04 y 1, `mirror` entre 0 y 1 y relieve procedural con `bump` y `scale`. El plano simula ondulaciones y los sólidos usan una textura mineral.
- `sky` controla el color de fondo. `fog` añade bruma con dispersión aproximada. `dust` añade partículas ámbar en tres planos de profundidad. `ambient` gradúa el relleno. `exposure` es un multiplicador lineal y `bloom` aplica una difusión multiescala a las altas luces en ambos formatos.
- Los parámetros de cámara, objetos, luces y ambiente aceptan valores estáticos o claves como `{"keys":[[0,[0,1,3]],[47,[1,2,7]]],"ease":"smooth"}`. Los fotogramas son enteros ordenados en el rango de la toma. La interpolación puede ser `linear`, `smooth` o `hold`. Se conserva la clave más cercana fuera del intervalo. `shape`, nombres y parámetros de formato son fijos.

## Límites

La geometría se restringe a estas cuatro primitivas y a 256 objetos por toma. La versión actual carece de importación de mallas, trazado de múltiples rebotes, transparencia, profundidad de campo y pases independientes de materiales o profundidad. La repetibilidad se comprueba en el mismo equipo. Entre plataformas pueden variar el redondeo y la compresión PNG. El llamador determina la carpeta permitida de salida y debe limitar los recursos si procesa encargos externos.
