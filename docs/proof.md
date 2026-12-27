# Prueba de referencia

Desde la raíz, `python3 tools/verify_cinema.py mediciones` crea una carpeta nueva y termina con error si una prueba falla. El clip FFV1 es Y′CbCr 4:4:4 de 10 bits, rango limitado, BT.709. El generador declara las mismas etiquetas en ambos extremos del codificador. Cada cuadro mide 1024 × 64. La salida de referencia se calcula en doble precisión a partir de los códigos escritos, sin leer el resultado del motor para construir las expectativas.

| Cuadro | Señal | Qué debe detectar |
| --- | --- | --- |
| 0 | Rampa ascendente Y′ 0–1023, Cb y Cr 512 | 877 niveles legales, 4096 píxeles por debajo y 5312 por encima |
| 1 | Rampa invertida | Orientación de las columnas y orden temporal |
| 2 | Ocho parches de color y niveles extremos | Posiciones del vectorscopio, separación de canales y bandas de falso color |
| 3 | Rampa con pendiente CDL de 0.5, estilo no_clamp | Cambio de nivel por clip y conservación de valores negativos |

Se permiten 3 × 10⁻⁷ unidades de error absoluto por componente RGB. Los conteos de forma de onda, histograma y vectorescopio deben coincidir en todas las celdas, incluidas las vacías. También se compara el color asignado a cada píxel y los recuentos por banda. Dos controles negativos alteran un componente en 1/1023 y una celda de la forma de onda en una unidad. Ambos deben fallar. Se conservan cuadros y medidas en NPZ sin objetos Python, previsualizaciones PNG y un resumen en `verification.json`.

En la ejecución inicial los errores máximos de los cuatro cuadros fueron 5.93325 × 10⁻⁸, 5.93325 × 10⁻⁸, 5.17804 × 10⁻⁸ y 2.96662 × 10⁻⁸ respectivamente. Las cuatro matrices de cada cuadro coincidieron y ambos controles negativos fallaron como se esperaba.

## Alcance

- `tests/test_float_source.py`, `test_aces.py` y `test_floatgrade.py` comprueban formatos, niveles, referencias de CPU de OCIO y valores de LUT y CDL. Instala la dependencia opcional de OCIO para que se ejecuten las pruebas ACES.
- `test_secondary.py`, `test_wheels.py` y `test_film.py` miden neutralidad, curvas, calificadores, respuesta espacial y grano.
- `test_sync.py`, `test_timecode.py` y `test_finishing.py` miden cortes, relojes fraccionarios y audio, incluidas señales que no alcanzan la sonoridad solicitada.
- `test_delivery.py`, `test_hdr.py` y `test_dcp.py` generan archivos, abren los contenedores y comparan muestras y metadatos. Las pruebas usan clips cortos. No constituyen una homologación de sala ni una revisión de duración cinematográfica.
- Los ensayos de navegador usan Node, el WASM real, archivos MP4 y un entorno DOM simulado. Hace falta una comprobación en el dispositivo de destino para conocer WebCodecs, memoria y comportamiento de la instalación.
