# Análisis, seguimiento y estabilización

Las tres funciones operan sobre video local. Usan FFprobe para validar el contenedor y OpenCV para decodificar y medir. No escriben en el original ni necesitan pesos, red o créditos.

```python
from pathlib import Path
from cutforge.vision import analyze, track, stabilize

path = Path("media/toma.mov")
report = analyze(path)
print(report["cuts"], report["warnings"])
# Mide 72 fotogramas a partir del 150. La caja está en píxeles de la toma.
motion = track(path, [520, 280, 96, 80], start=150, duration=72)
if motion["lost_at"] is None and not motion.get("truncated"):
    title = {"x": motion["x"], "y": motion["y"]}

camera = stabilize(path, start=150, duration=72, radius=8)
transform = {k: camera[k] for k in ("x", "y", "scale")}
```

## Reloj y coordenadas

- `start` es el índice absoluto del primer fotograma, contando desde cero. `duration` cuenta fotogramas de la fuente y se omite para llegar al final. `frames` indica cuántos se cubrieron. Si falta material al final de un tramo pedido, aparece `truncated: true`.
- `x` e `y` son pares `[fotograma_local, posición_normalizada]`. El centro del cuadro es `[0.5, 0.5]`. El eje Y aumenta hacia abajo. Una clave por fotograma evita interpolaciones intermedias.
- Para pegar directamente estas claves en una capa nueva, usa el mismo tramo, fps y encuadre, con velocidad 1 y offset 0. Si hay retiming, recorte, barras, rotación o reencuadre, convierte antes los tiempos y coordenadas. Conviene convertir las tomas de frecuencia variable a frecuencia constante antes de un seguimiento preciso.

## Lectura del informe

`analyze(path, start=0, duration=None, step=1)` busca cortes secos mediante diferencias de composición y distribución de color. Descarta destellos aislados. Cada índice de `cuts` marca el primer fotograma del plano entrante. `shots` ofrece `start`, `duration` y `mean_luma`. Con `step=4` se mide una de cada cuatro imágenes y se pueden omitir sucesos breves. Usa 1 para el control final. Barridos rápidos pueden parecer cortes. Los fundidos suaves pueden pasar inadvertidos.

`warnings` señala tramos negros (98.5 % de los píxeles por debajo de 12) o casi inmóviles (cambio medio inferior a 0.28 durante al menos medio segundo). Una pausa en un título puede ser intencional. Revisa los avisos antes de cortar.

`scopes` resume muestras SDR de 8 bits, con el eje mayor reducido a un máximo de 384 píxeles. La luma se estima con la conversión BGR a gris de OpenCV. Los conteos son orientativos tras decodificación, incluso en medios HDR o de 10 bits.

- `luma_histogram` contiene 256 conteos. `waveform` tiene 32 filas de brillo decreciente y 24 columnas de izquierda a derecha.
- `p01_p50_p99` incluye los percentiles 1, 50 y 99 de Y, R, G y B.
- `black_clip_pct` y `white_clip_pct` indican los porcentajes de muestras de luma en 0–1 y 254–255 respectivamente.

## Movimiento

`track(path, box, start=0, duration=None)` recibe `[izquierda, arriba, ancho, alto]` en píxeles, con un mínimo de 4 × 4. Conviene incluir un detalle contrastado y único. Combina flujo óptico Lucas–Kanade verificado en ambas direcciones con coincidencia de plantilla fija y adaptativa. Si se pierde la referencia, `lost_at` contiene el índice absoluto del primer fallo y se entregan únicamente las claves anteriores. Para seguir, redefine la caja desde ese índice. Cambios importantes de escala, rotación, textura u oclusión requieren revisión. `confidence` es una puntuación heurística por fotograma en 0–1.

`stabilize(path, start=0, duration=None, radius=12)` suaviza traslaciones con una ventana gaussiana de ±`radius` fotogramas. Funciona mejor al aplicarlo plano por plano cuando domina un fondo con textura. `resets` enumera los índices absolutos de baja confianza donde se reinició la trayectoria. `scale` es el zoom uniforme requerido para cubrir los bordes. Si `limited` es verdadero se limitó la compensación para no superar 1.18×. El resultado puede conservar movimiento residual, rotación, perspectiva o deformaciones de obturador rodante.
