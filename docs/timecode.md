# Código de tiempo

El montaje sigue contando fotogramas enteros desde cero. En los puntos de entrada, comienzos y duraciones también se pueden utilizar etiquetas de dos dígitos por campo. El separador final selecciona la numeración. Dos puntos indican numeración continua (NDF) y el punto y coma activa la numeración *drop-frame* (DF).

```json
{
  "version": 1, "width": 1920, "height": 1080,
  "fps": "30000/1001", "timecode": "01:00:00;00",
  "frames": "00:00:30;00", "assets": {},
  "layers": [
    {"id":"title", "text":"UMBRA", "start":"00:00:01;00", "duration":"00:00:02;00"}
  ]
}
```

En el ejemplo el proyecto comienza con la etiqueta `01:00:00;00`. El título entra en el cuadro 30, cuya etiqueta de entrega es `01:00:01;00`. La duración del proyecto es de 900 cuadros. La propiedad `timecode` define los metadatos de inicio. No desplaza las capas ni se resta a los tiempos de edición.

- `frames`, `start` y `duration` son tiempos transcurridos desde cero en el reloj del montaje. La normalización se aplica también a las composiciones anidadas, tanto si son listas como objetos con sus propias pistas.
- En audio, `in` usa el reloj del montaje. En video, `in` cuenta cuadros de la fuente. El motor resuelve los fps de cada fuente al leer una etiqueta de entrada. Para trabajar desde Python pasa `root` con la carpeta del proyecto o indica las frecuencias en un diccionario. Si el contenedor declara una frecuencia aproximada, utiliza índices enteros para esa toma.
- `parse` y `format_tc` usan aritmética entera y racional. Para los relojes fraccionarios declara `"24000/1001"`, `"30000/1001"` o `"60000/1001"` con su fracción exacta. La frecuencia `24000/1001` usa 24 etiquetas por segundo y numeración NDF.
- Las etiquetas admiten horas de 00 a 23 y minutos y segundos de 00 a 59. Las duraciones iguales o superiores a una jornada se especifican con un entero. La presentación de etiquetas vuelve a cero cada 24 horas de código de tiempo. Los proyectos sin etiquetas pueden seguir usando frecuencias que requieren más de dos dígitos.

## Transiciones DF

Solo se omiten números de etiqueta. Todas las imágenes se conservan. Al comienzo de cada minuto, excepto los divisibles entre diez, se saltan dos etiquetas a `30000/1001` y cuatro a `60000/1001`. El lector rechaza las etiquetas omitidas.

| Reloj | Fotograma | Etiqueta |
| --- | ---: | --- |
| 30000/1001 | 1 799 | `00:00:59;29` |
| 30000/1001 | 1 800 | `00:01:00;02` |
| 30000/1001 | 17 982 | `00:10:00;00` |
| 30000/1001 | 107 892 | `01:00:00;00` |
| 60000/1001 | 3 599 | `00:00:59;59` |
| 60000/1001 | 3 600 | `00:01:00;04` |
| 60000/1001 | 35 964 | `00:10:00;00` |

```python
from fractions import Fraction
from cutforge.timecode import parse, format_tc, normalize

fps = Fraction(30000, 1001)
n = parse("00:00:59;29", fps)
assert format_tc(n + 1, fps, drop=True) == "00:01:00;02"
# La entrada original se conserva. El resultado usa índices enteros.
normalizado = normalize(proyecto, {"camara": Fraction(24000, 1001)})
```

## Cortes J y L dentro de una composición

Una capa `comp` puede agrupar video y audio con el mismo reloj racional del proyecto. El ejemplo produce 24 cuadros a 24 fps. La imagen está visible del 5 al 14 inclusive. El sonido entra dos cuadros antes de la imagen y continúa tres después. La prueba `tests/test_sync.py` decodifica el PCM del MOV para comprobar los extremos.

```json
{
  "version":1,"width":160,"height":90,"fps":24,"frames":24,
  "timecode":"01:00:00:00","assets":{"s":"s.wav"},
  "layers":[{"id":"nest","start":2,"duration":18,"offset":2,
    "comp":{"frames":24,
      "audio":[{"id":"fx","source":"s","start":3,"duration":15}],
      "layers":[{"id":"v","solid":"#ffffff","start":5,"duration":10}]
    }
  }]
}
```

Los recortes preservan la posición de las envolventes. Los nombres de pistas se califican con la ruta de la composición, como `nest/fx`. Congelar la imagen permite que continúe el sonido. Con las etiquetas de entrada de video, los comandos resuelven la frecuencia de la fuente de forma automática. En una operación `set`, `start` y `duration` definen el intervalo del montaje. El fin es exclusivo. El campo `in` elige el cuadro de origen.
