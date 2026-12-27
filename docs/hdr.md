# Conservación de metadatos HDR10

El modo `delivery.hdr` conserva los metadatos estáticos de una fuente PQ durante cortes sin corrección de color. El video se vuelve a codificar como HEVC Main 10 en un MP4. La verificación compara los datos originales y los del archivo codificado. La recompresión puede cambiar los valores de imagen.

## Proyecto de ejemplo

Este fragmento completo toma los cuadros 4 a 19 de un archivo de 24 cuadros a 24 fps. El identificador de `hdr` corresponde al recurso de `assets`.

```json
{
  "version": 1,
  "width": 192,
  "height": 108,
  "fps": 24,
  "frames": 16,
  "assets": {"original": "source.mp4"},
  "layers": [
    {"id": "trim", "source": "original", "in": 4, "duration": 16}
  ],
  "delivery": {"preset": "hevc10", "hdr": "original"}
}
```

La resolución y la frecuencia deben coincidir con la fuente. Los cortes deben cubrir la línea de tiempo completa, sin huecos, superposiciones, textos ni efectos. Un cambio de color, escala o composición puede alterar la relación entre los metadatos y la imagen. Para un nuevo etalonaje corresponde preparar y verificar los metadatos del nuevo máster por separado.

## Datos que se conservan

- Video YUV 4:2:0 de 10 bits, rango limitado, primarias BT.2020, matriz BT.2020 no constante y transferencia PQ ST 2084.
- Ubicación de las muestras de croma declarada en la fuente.
- Coordenadas cromáticas de los primarios del monitor de masterización y del blanco en unidades de 1/50 000. Se conserva el gamut real del monitor, que puede diferir del contenedor BT.2020.
- Luminancias máxima y mínima del monitor en unidades de 1/10 000 cd/m².
- MaxCLL y MaxFALL de la fuente en cd/m². Son los valores declarados del programa original. Un recorte puede excluir el fotograma más luminoso, por lo que estas cifras pueden superar los máximos efectivos del fragmento.

El lector exige ambos bloques estáticos. Una fracción no representable, valores desconocidos de MaxCLL o MaxFALL, metadatos contradictorios o etiquetas incompatibles interrumpen el proceso. Se rechazan los indicadores de Dolby Vision y HDR dinámico que estén disponibles en la lectura. La comprobación usa los metadatos del flujo y de la primera imagen decodificada. No inspecciona cada imagen en busca de cambios posteriores.

## Prueba de ida y vuelta

```sh
python3 -m unittest discover -s tests -p test_hdr.py -v
```

La prueba crea una fuente de calibración con FFmpeg y libx265. Aísla 16 cuadros en YUV crudo, que carece de metadatos, y reconstruye los parámetros del segundo codificador desde la información de la fuente. También renderiza el recorte con el motor completo y compara el informe `hdr` con la salida del ensayo independiente.

| Dato observado | Fuente | Recorte verificado |
| --- | --- | --- |
| Cuadros | 24 | 16 |
| Resolución y frecuencia | 192 × 108 a 24 fps | 192 × 108 a 24 fps |
| Imagen | 10 bits, 4:2:0, PQ, BT.2020 NCL | 10 bits, 4:2:0, PQ, BT.2020 NCL |
| Croma | Superior izquierda | Superior izquierda |
| Verde, azul y rojo en unidades de 1/50 000 | (13250, 34500), (7500, 3000), (34000, 16000) | Iguales |
| Blanco en unidades de 1/50 000 | (15635, 16450) | Igual |
| Luminancia máxima y mínima del monitor | 1000,1234 y 0,005 cd/m² | 1000,1234 y 0,005 cd/m² |
| MaxCLL y MaxFALL | 1177 y 457 cd/m² | 1177 y 457 cd/m² |

Estos valores se introdujeron deliberadamente en la fuente sintética para detectar pérdidas de precisión. El resultado acredita la transferencia de datos. La apariencia en un monitor HDR y los niveles de luminancia del material requieren una revisión aparte.
