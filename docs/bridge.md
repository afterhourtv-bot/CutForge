# Puente local para Chrome

En una terminal interactiva, con el paquete instalado o desde su carpeta, inicia el motor en una carpeta dedicada a este trabajo.

```sh
python3 -m cutforge serve --root ./myjob
```

El servidor escucha solo en `127.0.0.1:7189`. Copia el token temporal que aparece al iniciar y pégalo en la extensión. La extensión usa ese puerto fijo. Para otros clientes locales, `--port` permite elegir otro. Con Ctrl+C se detiene el servidor. En cada inicio cambia el token. El servidor lo muestra una vez en la terminal y no lo escribe en disco. El cliente de Chrome puede mantenerlo en memoria de sesión hasta desconectarse.

El puente expone únicamente `POST /v1/command` con un [comando JSON](cli.md), cuerpo UTF-8 de hasta 2 MiB y cabeceras `Content-Type: application/json` y `Authorization: Bearer <token>`. La respuesta contiene `{"ok":true,"result":{}}` o `{"ok":false,"error":"…"}`. Una solicitud simultánea recibe HTTP 429. Espera a que termine el trabajo en curso antes de reintentar. Si se perdió la conexión mientras se escribía un archivo, comprueba primero si ya existe.

- El encabezado Host debe coincidir con la IP y el puerto. Usa la IP literal.
- Se admiten clientes locales sin Origin y extensiones de Chrome con un origen válido. La autorización sigue siendo obligatoria. No se admiten cookies, páginas web normales ni orígenes comodín.
- El token permite ejecutar los comandos sobre la carpeta seleccionada. Evita compartirlo, registrarlo en el historial o enviarlo con el proyecto. Abre solo medios y proyectos de confianza. No expongas el puerto mediante un túnel.
