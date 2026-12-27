# CutForge en el navegador

Elige el formato adecuado para tu equipo. El archivo HTML se abre directamente en un navegador compatible. La extensión añade el puente opcional de escritorio. La app instalable necesita una primera carga desde un sitio HTTPS.

## Extensión de escritorio

1. Guarda la carpeta completa de la extensión. Si viene dentro de un ZIP, descomprímelo.
2. En Chrome abre `chrome://extensions`. En Edge abre `edge://extensions`.
3. Activa el modo de desarrollador, pulsa **Cargar descomprimida** y selecciona la carpeta que contiene `manifest.json`.
4. Pulsa el icono de CutForge. La extensión abre el editor en una pestaña propia. El modo principal funciona dentro del navegador.

## Un solo archivo HTML

Desde el repositorio completo, `python3 tools/standalone.py CutForge.html` integra el editor del navegador, el módulo WebAssembly y la demostración en un archivo nuevo. Ábrelo en un navegador que permita scripts locales y WebCodecs. La vista previa de un gestor de archivos puede bloquear la ejecución.

## Primer montaje

Abre uno o varios archivos MP4, MOV o M4V con H.264 o HEVC. Para unir varios, usa material de la misma resolución y cadencia. La reproducción rápida es silenciosa. Para escuchar la mezcla, pulsa **Exportar** y revisa el video resultante antes de guardarlo.

La pestaña **Agente** acepta un arreglo JSON. Cada operación usa índices desde cero y deja fuera el fotograma `end`. Para probar en la demostración, conserva primero dos segundos y anima el contraste.

```json
[
  {"op":"trim","start":0,"end":48},
  {"op":"grade","contrast":[1,1.12],"saturation":0.92}
]
```

Para cargar una LUT, marca el rango y usa **Abrir** con un único archivo `.cube` 3D. Para medir un cuadro, aplica `[{"op":"grade","scopes":true}]` y mira la guía en **Agente**. Aplicar un plan sustituye la receta actual. Incluye tus operaciones anteriores o guarda primero la receta. La guía describe los índices y parámetros.

La corrección y la composición usan float32. La entrada depende de los planos que entregue el navegador. La conversión final de la vista y los codificadores del navegador es de 8 bits. El modo de escritorio ofrece la canalización de alta profundidad. Las funciones disponibles en el agente del navegador y los comandos del motor local tienen formatos JSON distintos.

## Motor local opcional

Para procesar los archivos de una carpeta con el motor de escritorio, instala primero sus dependencias desde el repositorio. En una terminal interactiva ejecuta el comando siguiente con una carpeta de trabajo que ya exista.

```sh
python3 -m cutforge serve --root ./myjob
```

En la extensión de escritorio, abre **Agente → Motor avanzado opcional**, pega el token que aparece en la terminal y pulsa **Conectar**. El token permanece en la memoria de sesión de la extensión. No lo guardes en un documento ni lo escribas en el panel JSON. Usa **Desconectar** para olvidarlo y detén el proceso con Ctrl+C para revocarlo. La extensión solo llama al servicio en `127.0.0.1:7189`. Elige una carpeta exclusiva para el trabajo.

- Para iniciar un montaje selecciona una fuente, escribe el destino `edit.json` y pulsa **Crear montaje**.
- Para recorrer los planos valida el proyecto, mueve el cursor o pulsa una pista. **Ver cuadro** pide un fotograma. **Revisar** compara hasta dos fotogramas a cada lado.
- Para guardar un corte usa **Edición** y un nombre nuevo en la misma carpeta del proyecto. Ajusta los identificadores y el fotograma del ejemplo según el informe de validación. El primer cuadro es 0.
- Para exportar elige una ruta nueva en **Salida** y pulsa **Renderizar**. No cierres el servidor durante la operación.
- Para una escena 3D indica el JSON de la escena en **Fuente o escena 3D** y una carpeta nueva en **Destino nuevo**.
- Para enviar otras operaciones abre **Comando JSON**. **Reusar JSON** carga el último comando sin ejecutarlo. Todas las rutas son relativas a la carpeta elegida.

```json
{"command":"review","project":"edit.json","at":12}
```

## Versión web instalable

Desde el repositorio completo, `python3 tools/pwa.py sitio` prepara una carpeta estática independiente con el editor del navegador. El comando no sube archivos. La versión web prescinde del puente local y sus permisos.

La instalación en teléfono requiere que la carpeta se sirva por HTTPS. El servidor debe entregar `.wasm` como `application/wasm` y los archivos JavaScript con su tipo correcto. En iPhone abre el sitio con Safari, usa **Compartir → Añadir a pantalla de inicio** y selecciona **Abrir como app web** si aparece. En Android abre el menú de Chrome y elige **Instalar aplicación** o **Añadir a pantalla de inicio**.

El servicio de caché prepara los archivos de la app tras la primera conexión. Mantén abierta la página hasta que cargue la demostración, cierra y vuelve a abrir con conexión y comprueba que puedes iniciar sin red. El navegador puede eliminar datos locales por falta de espacio. Al actualizar el sitio, cierra todas las ventanas anteriores de la app para que se active la versión nueva. No respalda los videos que selecciones ni tus ediciones. Exporta tus resultados antes de cerrar. La memoria, los códecs y la disponibilidad de exportación dependen del dispositivo y del navegador.
