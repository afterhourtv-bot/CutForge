# Mezcla local

El motor de Python genera un WAV estéreo PCM de 24 bits a 48 kHz. Las posiciones de edición están en fotogramas del proyecto. Cada frontera se redondea una vez al reloj de muestras, también a 30000/1001 fps. El archivo de trabajo de coma flotante requiere unos 1,38 GB por hora y el máster unos 1,04 GB por hora. Se admite hasta el límite RIFF de 4 GiB por máster.

Ejemplo para un proyecto de 240 fotogramas con una voz que entra en el segundo 2 a 24 fps.

```json
{
  "assets": {"voice":"voz.wav","room":"ambiente.wav"},
  "audio": [
    {"id":"voz","source":"voice","start":48,"in":0,"duration":108,
     "role":"dialogue","highpass_hz":75,"eq":[{"hz":2500,"db":2,"q":1.2}],
     "gain_db":-2,"fade_in":2,"fade_out":4},
    {"id":"aire","source":"room","duration":240,"role":"bed",
     "gain_keys":[[0,-8],[36,-3],[228,-3],[240,-15]],"fade_out":12}
  ],
  "mix": {"target_lufs":-16,"peak_db":-1.5,"duck_db":-10,
          "duck_threshold_db":-36,"attack_ms":20,"release_ms":300}
}
```

Cada clip necesita un `id` único, `source` y `duration`. La primera pista de audio del archivo se convierte a estéreo. El inicio `start` y la entrada `in` valen cero por defecto. Si la fuente se agota, `short_tracks` informa las muestras que quedaron en silencio. Una fuente sin audio utilizable produce un error.

- `gain_db` fija el volumen base. `gain_keys` suma una curva lineal en dB con pares de fotograma local y ganancia. Fuera del intervalo se mantiene el primer o último valor. Los fundidos `fade_in` y `fade_out` usan una curva de seno.
- `pan` atenúa el canal opuesto, desde −1 a la izquierda hasta 1 a la derecha. El centro preserva ambos canales.
- `lowpass_hz`, `highpass_hz` y hasta 16 bandas de `eq` procesan cada clip antes de la mezcla. Al dividirlo, `envelope_offset` y `envelope_duration` conservan la automatización y la historia de los filtros.
- `duck_db` atenúa el grupo `bed` siguiendo la energía de `dialogue` en ventanas de 5 ms. El rol predeterminado `fx` queda fuera del control. Sin ese ajuste se mezclan directamente.
- La normalización es opcional. El motor mide LUFS integrados y pico real, ajusta una única ganancia para preservar la dinámica y vuelve a medir el WAV. El techo predeterminado es −1 dBTP, con 0,02 dB de margen. Si `peak_limited` es verdadero, manda el techo. El silencio o una señal demasiado corta pueden producir métricas nulas. Para verificar el resultado tras codificar AAC se usa `cutforge.audio.measure_audio(path)`.

La demostración UMBRA crea sus cinco efectos desde cero con ruido filtrado, transitorios, resonancias y reflexiones. Se reconstruyen con `python3 tools/foley.py carpeta_nueva`. El fragmento `foley.json` contiene las pistas y su mezcla para 240 fotogramas a 24 fps.

## Perfiles de sonoridad y revisión del máster

Para usar un perfil, sustituye el objeto `mix` del proyecto por una de estas opciones. Los valores explícitos `target_lufs` y `peak_db` tienen prioridad sobre el perfil. Al reutilizar un proyecto, revisa si ya tenía esos campos.

| Configuración de `mix` | Objetivo | Techo del máster | Uso |
| --- | ---: | ---: | --- |
| `{"preset":"broadcast"}` | −23 LUFS | −1 dBTP | Referencia de emisión estéreo. |
| `{"preset":"theatrical"}` | −27 LUFS | −2 dBTP | Preescucha interna estéreo. |
| `{"preset":"theatrical","target_lufs":-25,"peak_db":-4}` | −25 LUFS | −4 dBTP | Preescucha con objetivos personalizados. |
| `{}` | Sin objetivo | −1 dBTP | Conserva la ganancia si hay margen de pico. |

**El perfil teatral es una preescucha interna configurable.** El informe lo identifica con `preset_scope: "house_preview"`. Un objetivo integrado estéreo por sí solo no acredita una mezcla para salas, la calibración de escucha ni el cumplimiento de una entrega cinematográfica. Verifica por separado los requisitos del destino final.

El mezclador conserva la dinámica. Si un pico impide subir el nivel, respeta el techo y señala la desviación. En el caso de señales cercanas a la puerta de medición, prueba una segunda corrección y solo la conserva si la nueva medición mejora sin sobrepasar el techo. La tolerancia interna es de ±0,2 LU.

| Campo de la mezcla | Interpretación |
| --- | --- |
| `track_meters[id]` | Sonoridad integrada, pico real y pico de muestra del clip tras ecualización, panorama, fundidos, automatización y atenuación por diálogo. Se mide el audio decodificado antes de sumarlo a las demás pistas y antes de la ganancia del máster. |
| `samples`, `short`, `padded_samples` dentro del medidor | Muestras estéreo efectivas del clip, fuente agotada antes de tiempo y muestras de silencio añadidas al final. El medidor individual excluye ese relleno. |
| `peak_status` | `ok`, `above_ceiling`, `above_zero` o `silent`. Un pico sobre cero en el bus flotante avisa de un exceso antes de la normalización. |
| `target_met`, `loudness_error_lu` | Indican si se cumplió la tolerancia y la diferencia entre medida y objetivo. Un error negativo significa que la mezcla quedó por debajo. |
| `target_status` | `met`, `peak_limited`, `silent`, `unmeasurable`, `out_of_tolerance` o `unrequested`. |
| `audio_check` en el informe de video | Vuelve a medir el archivo codificado. AAC puede cambiar el pico real. Un flujo presente puede ser silencioso. |

## Mediciones de control

Resultados locales con FFmpeg 7.1. La referencia fue una señal estéreo de 1 kHz de dos segundos a 48 kHz, con amplitud de 8192 en PCM de 16 bits. Para comprobar la exportación se decodificaron también los dos canales AAC a 224 kb/s.

| Señal | Perfil | WAV integrado | Pico real WAV | Señal AAC decodificada |
| --- | --- | ---: | ---: | --- |
| Referencia | Broadcast | −23,05 LUFS | −22,99 dBTP | −23,05 LUFS y −22,88 dBTP |
| Referencia | Preescucha teatral | −27,05 LUFS | −26,99 dBTP | −27,05 LUFS y −26,62 dBTP |
| Silencio digital | Broadcast | Sin lectura | Sin lectura | RMS 0 en ambos canales |
| Transitorio de alta cresta | Broadcast | −38,84 LUFS | −1,02 dBTP | Se verificó solo el WAV |
| UMBRA, cinco pistas, diez segundos | Broadcast | −22,99 LUFS | −8,08 dBTP | Se verificó solo el WAV |

La prueba de UMBRA usó una copia de los cinco efectos con `mix` sustituido por el perfil de emisión. El clip `impact` midió −13,99 LUFS y −2,62 dBTP antes del máster. La mezcla de 480 000 muestras alcanzó el objetivo con un error de +0,01 LU. El transitorio aislado mostró el caso contrario. El pico limitó la ganancia y el informe marcó un error de −15,84 LU.

Para repetir las pruebas de referencia desde la raíz del repositorio, ejecuta ambos grupos.

```sh
python3 -m unittest discover -s tests -p test_audio.py -v
python3 -m unittest discover -s tests -p test_finishing.py -v
```

## Sincronía de audio incrustado

Al usar un video como fuente de audio, el cero del clip coincide con la primera imagen del video. Se calcula la diferencia entre el inicio de video y la primera marca temporal del audio decodificado. Si el códec descarta muestras de preparación, la marca del audio efectivo tiene prioridad sobre el inicio del primer paquete. El cálculo conserva las fracciones de la base de tiempo hasta redondear a la muestra más cercana de 48 kHz. Cuando faltan marcas de ambos flujos para calcular una diferencia, se usa un origen común.

- Si el sonido comienza medio segundo después de la imagen, el primer segundo contiene 24 000 muestras estéreo de silencio inicial y las primeras 24 000 muestras de sonido. Un corte con entrada a un cuarto de segundo conserva 12 000 muestras de silencio.
- Si el sonido comienza un cuarto de segundo antes, la primera imagen coincide con la muestra de audio 12 000. El mezclador omite las anteriores. Si se agota la fuente antes de terminar la selección, el informe indica el relleno final.
- Los recursos de audio independientes, incluido M4A, conservan el origen de su primera muestra. Una portada de álbum no se interpreta como una pista de video de referencia.

En `track_meters[id]`, `source_offset_samples` es la diferencia original con signo y `leading_silence_samples` indica qué parte del retraso cae dentro del recorte. La suma de `leading_silence_samples`, `samples` y `padded_samples` coincide con la longitud de la selección. El medidor incluye el retraso inicial y excluye el relleno por fin de fuente. Un clip íntegramente anterior al sonido se informa como silencioso.

Este ajuste corrige el desfase de arranque. Las discontinuidades posteriores de las marcas de tiempo y el material con frecuencia variable requieren una conformación previa. Las entradas de audio siguen expresándose en fotogramas del montaje.

```sh
python3 -m unittest discover -s tests -p test_offsets.py -v
```
