# Entrega desde el motor de agentes

Se conserva el comando `render`. El objeto `delivery` es opcional y pertenece al proyecto. Las salidas siempre deben tener nombres nuevos. Al omitir el objeto, .mp4 selecciona H.264 y .mov selecciona ProRes HQ. Para seleccionar otro perfil, incluye por ejemplo `"delivery":{"preset":"dnxhr_hqx"}` en el proyecto y solicita un destino .mov.

| Preset | Destino | Imagen | Audio si hay pistas |
| --- | --- | --- | --- |
| `h264` | .mp4 | AVC High, 8 bits 4:2:0, Rec.709 | AAC estéreo |
| `prores_422_hq` | .mov | ProRes HQ, apch, 10 bits 4:2:2, Rec.709 | PCM24 estéreo |
| `dnxhr_hqx` | .mov | DNxHR HQX, AVdh, 10 bits 4:2:2, Rec.709 | PCM24 estéreo |
| `hevc10` | .mp4 | HEVC Main 10, hvc1, 10 bits 4:2:0, Rec.709 o Rec.2100 | AAC estéreo |
| `dcp` | nueva carpeta | [TIFF X′Y′Z′](dcp.md), 12 bits significativos | WAV PCM24 estéreo separado |

Los tres perfiles de 10 bits se probaron en archivos reales de 640 × 360 a 24 fps. Las pruebas incluyen negro, blanco, rojo y gris y comparan las medianas de Y′, Cb y Cr decodificadas con tolerancia de tres códigos. DNxHR precisa un ráster mínimo de 256 × 120. La disponibilidad de un codificador depende de la compilación de FFmpeg del equipo de render. Un error de codificación o discrepancia de perfil interrumpe la entrega.

La conversión a Y′CbCr parte directamente de RGB flotante. `pre_encode_rgb` informa del mínimo, máximo y número de **componentes** por debajo de 0 y sobre 1 antes de limitar para video. Las salidas de 10 bits usan luma 64–940 y croma 64–960. El filtro horizontal para croma situado a la izquierda usa pesos 1/4, 1/2 y 1/4. La reducción vertical centrada promedia dos filas. La comprobación final compara códec, perfil, FourCC, formato, primarias, transferencia, matriz, duración, fotogramas y código de tiempo si se pidió. En MOV ProRes con nclc algunos lectores no indican el rango. Se acepta que falte esa bandera y se comprueban las muestras en las pruebas. Para observar una exportación decodificada, vuelve a importarla con `init` y usa `review` con `scopes` habilitado.

Para HEVC con gestión ACES selecciona `color.output` igual a `pq1000` o `hlg1000`. Se escriben BT.2020, matriz no constante y transferencia ST 2084 o ARIB STD-B67 respectivamente. Estos modos no generan datos de un monitor de masterización. El [traspaso HDR10 estático](hdr.md) se activa con el nombre de una fuente PQ compatible en `delivery.hdr`. No se autoriza copiar esos metadatos sobre una nueva gradación. Las pruebas de software no sustituyen la revisión en un monitor calibrado ni la aceptación del distribuidor.
