# Swords of Justice Hunter

[English](README.md)

Caza shiny automática de Pokémon estáticos en **Pokémon Espada y Escudo**, con el truco del
campamento: abre el campamento, sale, y el Pokémon que tienes delante vuelve a aparecer. Una
capturadora le deja ver cada fotograma de la entrada del combate; un ESP32 con el firmware de
[Pokémon Automation](https://github.com/PokemonAutomation/Arduino-Source) hace de mando.
Huye de cada encuentro normal; cualquier cosa que pueda ser un shiny para la caza y deja la
consola sin tocar para ti.

Pensado para Cobalion, Terrakion y Virizion (los Espadachines Místicos), y sirve para
cualquier Pokémon estático que vuelva a salir con el truco del campamento.

## Cómo decide

Dos comprobaciones independientes; cualquiera de las dos para la caza:

- **Chispas.** El detector de chispas shiny de Pokémon Automation, sobre cada fotograma
  1080p de la entrada del Pokémon salvaje.
- **Tiempos.** La animación de chispas de un shiny retrasa el siguiente diálogo unos
  2 segundos. Cada caza aprende cuánto duran normalmente sus diálogos (calibración) y para
  ante cualquier cosa que no encaje, así que caza incluso un shiny cuyas chispas se vean mal.

Solo huye cuando el encuentro ha sido completamente normal. Cuando para, mantiene el botón de
Captura para que la Switch guarde los últimos 30 segundos, guarda su propio vídeo, pita y
puede avisar por Discord.

## Qué necesitas

- Una Nintendo Switch (vale la Switch 2) con Pokémon Espada o Escudo.
- Una capturadora que dé **1080p a 60 fps** al PC.
- Un **ESP32 o ESP32-S3** con el firmware de Pokémon Automation, configurado una vez con
  SerialPrograms como mando de tu Switch y enchufado al PC por USB.
- Windows 10 u 11.
- En el juego: ponte delante del Pokémon de forma que al salir del campamento empiece el
  combate. Vale cualquier equipo y cualquier idioma del juego; el Pokémon que va delante y
  el idioma solo cambian los tiempos, y eso lo mide la calibración.

## Instalación

1. Descarga `SwordsOfJusticeHunter-<versión>-win64.zip` de
   [Releases](https://github.com/xmarston/swords-of-justice-hunter/releases).
2. Descomprímelo donde quieras. No hay nada más que instalar: Python y ffmpeg van dentro.
3. Cierra **SerialPrograms** y **OBS** (o lo que esté usando el mando o la capturadora).
4. Doble clic en **`Swords of Justice Hunter.exe`**. Usa
   **`Swords of Justice Hunter (log).cmd`** si además quieres ver el log.

Todo lo que guarda la app (ajustes, cazas, logs, vídeos) va en la carpeta `data` junto al
.exe, así que puedes mover la carpeta o llevarla en un USB.

## Primer arranque

Una página comprueba cuatro cosas antes de empezar:

1. SerialPrograms y OBS están cerrados.
2. El mando: elige el puerto del ESP32 y pulsa **Probar**.
3. La capturadora: elígela y mira la vista previa.
4. Dónde está el **Campamento** en tu menú X (dos filas de cinco iconos; por defecto es el
   último, el 10).

Después crea tu primera **caza**: el Pokémon que buscas y un nombre, por ejemplo
"Terrakion – Tornadus" si Tornadus va delante en tu equipo.

## Cazar

- **Iniciar caza** arranca desde el mapa, el menú X o el campamento. Los 5 primeros
  encuentros de una caza nueva la **calibran**: tienen que verse normales y coincidir entre sí.
- **Parar** nunca pulsa nada más en la Switch.
- Cuando para por algo raro, mira la pantalla. Si es shiny, captúralo. Si no lo es,
  **No es shiny, seguir** huye y vuelve a empezar. Si has cambiado el Pokémon que va delante,
  **Recalibrar** vuelve a medir los diálogos.
- El **mando manual** manda pulsaciones sueltas con la caza parada, más "Huir del combate" y
  "Cerrar menús".
- **Probabilidad shiny** muestra la probabilidad de haberlo visto ya, con y sin amuleto iris.
- **Discord**: pega la URL de un webhook para recibir un mensaje cuando la caza pare por un
  posible shiny (con captura de pantalla y vídeo). **Elegir avisos…** enseña cada mensaje tal
  como llega y enciende o apaga el resto: problemas (una parada por error, o la consola
  dormida con un shiny esperando), casi shiny con su vídeo, y un resumen cada 1, 3 o 6 horas.
- **Ver desde el móvil** sirve la página en tu red local.
- **Capturar…** (en un posible shiny o un encuentro raro) abre las Poké Balls con X, te deja
  elegir la Master Ball con ◀ ▶ mirando la imagen en directo y la lanza con A cuando lo
  confirmas. Lee la pantalla antes de cada pulsación y se niega si caería en el menú de
  combate. Por ahora la ball se elige a mano.
- **Versiones nuevas**: la app pregunta a GitHub por la última release al arrancar, una vez al
  día y cuando la vuelves a abrir mientras está abierta, y muestra una franja si hay una más
  nueva. Ajustes > **Buscar versiones nuevas** lo apaga.
- **Actualizar y reiniciar**, en esa franja, descarga la release, la comprueba con la huella
  SHA-256 que publica GitHub, cambia los archivos de la app y la vuelve a abrir. `data`
  (ajustes, cazas, vídeos) no se toca, y la versión anterior queda en `data\update\previous`.
  Está desactivado mientras cazas o con una parada por revisar, y si algún archivo no se puede
  cambiar vuelve la versión anterior tal cual.

Una caza es el Pokémon que buscas con un Pokémon concreto al frente de tu equipo. Ten una
caza por combinación y cambia entre ellas desde la tarjeta de arriba.

## Problemas frecuentes

| Problema | Qué hacer |
| --- | --- |
| "No puedo abrir COMx" | SerialPrograms (u otro programa) tiene el puerto. Ciérralo. |
| El ESP32 responde pero la Switch no lo ve | 1. **Quita el cable USB del ESP32 y vuelve a conectarlo**, espera 5 s y pulsa **Comprobar** (casi siempre basta). 2. Mira que la Switch esté despierta y en el juego: si la capturadora dice «No Signal», está dormida. 3. En la Switch, Ajustes de la consola → Mandos y accesorios (Mandos y sensores en la Switch 1) → «Comunicación por cable del mando Pro»: activada. 4. Cierra SerialPrograms. La app muestra estos pasos debajo del estado del mando. |
| "La capturadora está ocupada" | Cierra OBS o lo que esté mostrando la capturadora y pulsa **Reintentar**. |
| Para porque un diálogo dura unas décimas más o menos | Has cambiado el Pokémon de delante: **Recalibrar**. |
| Para nada más empezar: "hay un combate en pantalla que no he visto empezar" | Ya había un combate en pantalla. Termínalo o huye, y luego empieza. |

Los logs están en `data/logs`, un fichero por día.

## Desde el código

Necesitas [uv](https://docs.astral.sh/uv/) y ffmpeg en el PATH.

```powershell
uv sync
uv run python -m sojhunter
```

Antes de enviar un cambio, pasa las mismas comprobaciones que CI. Con
`uv run pre-commit install` se ejecutan el lint, el formato y los tipos en cada commit:

```powershell
uv run ruff format .     # formato (estilo Black, 88 columnas)
uv run ruff check .      # lint
uv run mypy              # tipos en modo estricto
uv run pytest            # tests; no hace falta mando ni capturadora
```

Para generar la carpeta portable y el zip (`dist/`) con un ffmpeg GPL (los vídeos usan libx264):

```powershell
.\packaging\build.ps1 -FFmpeg "C:\ruta\a\ffmpeg.exe"
```

Subir un tag `v*` que coincida con `src/sojhunter/__init__.py` genera el zip en GitHub
Actions y publica una release. En `tools/` están los scripts para medir y ajustar los
detectores sobre grabaciones.

## Créditos y licencia

Licencia MIT, ver [LICENSE](LICENSE). El detector de chispas y el protocolo del mando son
ports de SerialPrograms de [Pokémon Automation](https://github.com/PokemonAutomation/Arduino-Source)
(MIT), cuyo firmware para el ESP32 usa esta app. Los avisos de terceros, incluido el ffmpeg
que va incluido, están en [NOTICE.md](NOTICE.md).

Pokémon es una marca de Nintendo, Creatures Inc. y GAME FREAK inc. Este proyecto no está
afiliado ni respaldado por ellos. El icono de la app es fan art de Cobalion, Terrakion y
Virizion hecho para este proyecto.
