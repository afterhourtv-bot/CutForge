# Operaciones de montaje

`cutforge.edit.apply(proyecto, operaciones)` devuelve una copia profunda. Cada operación usa fotogramas enteros de la línea de tiempo resultante del paso anterior. Si un paso falla, la función lanza `ValueError` con su índice y conserva intactos tanto el proyecto inicial como las instrucciones. Tras editar, valida la copia con los medios disponibles antes de renderizar.

Por ejemplo, para separar una toma de 72 fotogramas que comienza en cero, mantener ocho fotogramas en pausa y quitar un tramo con su audio, usa esta lista.

```json
[
  {"op":"split","id":"v1","at":24,"right_id":"v2"},
  {"op":"freeze","id":"v2","at":30,"duration":8},
  {"op":"ripple_delete","start":48,"duration":6}
]
```

Los índices empiezan en cero. Los intervalos incluyen su inicio y excluyen el extremo final. Los ID deben ser únicos entre las capas y el audio del proyecto principal. Las composiciones anidadas se tratan como una capa. El montaje conserva el orden de apilamiento.

| Operación | Campos | Efecto |
| --- | --- | --- |
| `split` | `id, at, right_id` | Divide dentro del clip. El ID original queda a la izquierda. |
| `trim` | `id, start, duration` | Conserva un subtramo en su posición absoluta. |
| `move` | `id, start` | Cambia el inicio del clip. |
| `duplicate` | `id, new_id`, opcional `start` | Copia el clip justo después del original en la pila. |
| `remove` | `id` | Quita el clip y deja su espacio. |
| `add` | `track, clip`, opcional `index` | Inserta el objeto completo en `layers` o `audio`. Por defecto se añade al final. |
| `set` | `id, values` | Reemplaza propiedades completas por clave. No admite cambiar el ID. |
| `freeze` | `id, at, duration` | Congela la capa visual en ese tramo y vuelve al reloj original al terminar. No altera el audio. |
| `replace_frame` | `at, source`, opcionales `id, in` | Añade arriba una capa de un fotograma tomada de un recurso declarado. El alfa deja ver el fondo. |
| `ripple_delete` | `start, duration` | Elimina ese intervalo para todas las capas y pistas, y acorta el proyecto. |
| `insert_gap` | `start, duration` | Abre espacio en todas las pistas, divide los elementos que cruzan el punto y alarga el proyecto. |

Al dividir o recortar se conserva el reloj de animación con `offset`. Los medios visuales mantienen su `in` original en fotogramas de fuente, incluso con velocidades fraccionarias. Una pausa usa `hold` en el reloj local original. Para reproducir un video hacia atrás desde su fotograma 119, usa `{"op":"set","id":"v1","values":{"in":119,"speed":-1,"offset":0}}` en una capa sin pausa y con suficientes fotogramas disponibles. El audio se edita por separado.

En audio, `in` avanza en fotogramas del proyecto. `envelope_offset` y `envelope_duration` conservan las curvas de ganancia y los fundidos del clip original. Los tramos nuevos de una operación automática reciben sufijos como `_part2`, `_hold` o `_resume`, con un número adicional si el nombre ya existe. Lee los ID resultantes antes de encadenar cambios sobre esos tramos.
