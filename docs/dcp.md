# Secuencia para masterización de cine

El preset `dcp` entrega imágenes X′Y′Z′ independientes para un flujo de preparación de DCP. La carpeta requiere una etapa posterior de empaquetado y verificación en sala. No contiene JPEG 2000, MXF, CPL, PKL, ASSETMAP ni cifrado. Tampoco añade líder, cuenta atrás, barras negras o cuadros extra.

## Configuración

Usa 24 fps exactos. Elige una de estas cuatro dimensiones activas y configura la vista ACES del proyector. Conforma antes el material a 24000/1001. La validación rechaza la salida Rec.709 y los proyectos sin gestión de color.

| Formato | 2K | 4K |
| --- | --- | --- |
| Flat | 1998 × 1080 | 3996 × 2160 |
| Scope | 2048 × 858 | 4096 × 1716 |

Ejemplo de un proyecto de un cuadro para comprobar el flujo con el comando habitual `render`.

```json
{
  "version":1, "width":2048, "height":858, "fps":24, "frames":1,
  "timecode":"01:00:00:00",
  "assets":{},
  "color":{"mode":"aces","output":"p3-dci"},
  "layers":[{"id":"plate","solid":"#cc9966","duration":1}],
  "delivery":{"preset":"dcp"}
}
```

```sh
python3 -m cutforge run --root ./myjob '{"command":"render","project":"edit.json","out":"master"}'
```

`out` debe ser un nombre de carpeta nuevo. La secuencia empieza en cero, con la etiqueta de inicio en el manifiesto si se especificó. El perfil admite P3-DCI y P3-D65 con gamma de proyector 2.6. P3-D65 aquí corresponde a `p3-d65`, una vista de proyección. No se debe sustituir por Display P3 de escritorio.

## Conversión y comprobaciones

1. Se obtiene la imagen flotante con la vista de salida ACES ya aplicada. Los componentes RGB fuera de 0–1 se limitan únicamente para la entrega y se registra cuántos píxeles se vieron afectados.
2. Se eleva cada componente P3 a 2.6 y se convierte a XYZ con la matriz de primarias P3, usando el blanco de la vista seleccionada. El blanco de referencia tiene Y de 48 cd/m². La transformación no vuelve a adaptar el blanco.
3. Cada componente XYZ relativo se multiplica por 48/52.37, se acota a 0–1 y se eleva a 1/2.6. La cuantización utiliza `floor(4095 × valor + 0.5)`. Solo el cálculo del cuantizador final se efectúa en doble precisión para reducir errores de redondeo.
4. Se almacena el código de 12 bits desplazado cuatro posiciones a la izquierda. Los canales TIFF nominales R, G y B contienen X′, Y′ y Z′ en ese orden, en palabras de 16 bits sin signo, con el byte más significativo primero. Se escribe una sola tira sin compresión orientada desde arriba a la izquierda. Los cuatro bits inferiores quedan a cero según la especificación de DCI.
5. Se relee cada archivo para comprobar tamaño, alineación y SHA-256. En el blanco de proyector RGB (1, 1, 1), los códigos antes del desplazamiento son (3794, 3960, 3890) en P3-DCI y (3883, 3960, 4092) en P3-D65.

La carpeta `CutForge.Reel_1` contiene únicamente la secuencia numerada de TIFF. Al importar en una herramienta de empaquetado, selecciona X′Y′Z′ ya codificado para evitar una segunda conversión de RGB. El archivo `manifest.json` registra el perfil, la vista, las dimensiones, el recuento y los hashes. Si el montaje tiene audio, `audio.wav` contiene la mezcla estéreo PCM de 24 bits y 48 kHz, con 2000 muestras por canal y fotograma. Este flujo no genera una mezcla multicanal de sala.

Cada cuadro ocupa `ancho × alto × 6 + 512` bytes. Un minuto de 2K Flat requiere aproximadamente 18.64 GB solo para imagen. La exportación necesita espacio suficiente para la secuencia completa.

## Referencias técnicas

- [Digital Cinema Initiatives, Digital Cinema System Specification, sección 3.2.2](https://dcss.dcimovies.com/latest/dcss.html).
- [SMPTE RP 428-5, estructura y etiquetas TIFF](https://pub.smpte.org/latest/rp428-5/rp0428-5-2010.pdf).
- [SMPTE ST 2067-40, tablas de colorimetría y cuantización](https://pub.smpte.org/pub/st2067-40/st2067-40-2021.pdf).
- [International Color Consortium, cromaticidades y transferencia P3](https://registry.color.org/rgb-registry/dcip3).
