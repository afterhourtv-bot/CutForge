# Grano, halación y difusión óptica

Para empezar, procesa primero la difusión de la lente, luego el reflejo interno de la película y al final el grano. Esta cadena conserva el detalle en medios tonos y deja una franja cálida donde la luz intensa toca una zona oscura.

```json
{
  "effects": [
    {"op":"bloom","amount":0.11,"radius":18,"threshold":0.75,"knee":0.3},
    {"op":"halation","amount":0.17,"radius":8,"threshold":0.56,"knee":0.25},
    {"op":"grain","amount":0.009,"size":1.1,"roughness":0.47,"chroma":0.11,"seed":42}
  ]
}
```

El motor de Python trabaja en RGB de 32 bits por canal. Con ACES activo, las tres operaciones reciben luz lineal ACEScg y calculan la luminancia con los coeficientes AP1. En proyectos anteriores se asume una pantalla Rec.709 con gamma 2,4. Se linealiza la señal conservando el signo y se vuelve a codificar al terminar cada nodo. El umbral se mide en luz lineal en ambos casos. Si el material de entrada es logarítmico, declara su espacio de color antes de ajustar estos efectos.

## Ajustes compartidos

Cada nodo acepta `mask`, `mix` y parámetros animados. Una cantidad de cero conserva intacta la imagen. `radius` y `size` se miden en píxeles de la imagen que recibe el efecto. Si pasas de una previsualización a 1080p a un máster de 2160p, duplica ambas medidas para mantener la escala aparente.

| Parámetro | Intervalo | Valor inicial | Qué cambia |
| --- | --- | --- | --- |
| `grain.amount` | 0 a 0,25 | 0,015 | Desviación aproximada en gris lineal del 18 % a intensidades bajas. |
| `grain.size` | 0,25 a 8 | 1 | Tamaño espacial del grano. |
| `grain.roughness` | 0 a 1 | 0,45 | Peso de la textura gruesa frente a la fina. |
| `grain.chroma` | 0 a 1 | 0,12 | Fracción de grano independiente por canal. Con cero, los tres canales comparten la misma modulación. |
| `grain.seed` | 0 a 2147483647 | 0 | Semilla redondeada al entero más cercano. |
| `bloom.amount` | 0 a 1 | 0,18 | Fracción del exceso de luz que se redistribuye. |
| `halation.amount` | 0 a 2 | 0,22 | Intensidad del reflejo sobre la zona vecina. |
| `radius` | 0,25 a 256 | 15 en bloom y 9 en halación | Radio base de difusión. |
| `threshold` | 0 a 64 | 0,65 en bloom y 0,6 en halación | Luminancia de activación. Admite altas luces por encima de 1. |
| `knee` | 0 a 1 | 0,35 en bloom y 0,25 en halación | Suavidad a cada lado del umbral. Un valor de 0,25 hace una transición desde el 75 % hasta el 125 % del umbral. |

## Cómo se forman los efectos

**Grano.** Dos campos aleatorios suavizados a distinta escala modelan los grupos de granos. Su varianza se normaliza para que el cambio de tamaño conserve la intensidad. La fluctuación de densidad depende de la exposición, alcanza su mayor amplitud cerca del gris medio y disminuye hacia las sombras profundas y las altas luces. Se corrige la media de la ganancia para evitar un aumento sistemático de brillo. La semilla, el fotograma local y el índice del nodo determinan el patrón. Si reordenas los nodos o cambias el fotograma, cambia la textura.

**Halación.** La luz que alcanza el soporte de la película puede regresar a la emulsión. El modelo RGB aproxima ese retorno con dos trayectos de difusión. El rojo tiene mayor alcance e intensidad, seguido del verde y el azul. Cada componente proviene de su propio canal. El efecto añade el retorno que excede la señal local, de modo que las zonas iluminadas uniformemente mantienen su color. Es una aproximación fotográfica de tres canales sin calibración para una película comercial concreta.

**Bloom.** Se extrae la luz que excede el umbral manteniendo la proporción de los canales. Se redistribuye mediante tres perfiles de difusión con radios relativos 0,21, 0,72 y 1,86 y pesos 52 %, 33 % y 15 %. La energía que sale del centro se descuenta de la imagen directa. Los bordes reflejados mantienen la suma de luz lineal por canal incluso con fuentes junto al borde. Esta conservación se refiere al nodo completo antes de cualquier máscara espacial, recorte o transformación de salida.

## Verificación local

```sh
python3 -m unittest discover -s tests -p test_film.py -v
```

Las pruebas miden el comportamiento según la exposición, la correlación espacial y entre canales, la repetibilidad del grano, el alcance por canal de la halación y la energía y extensión del bloom. Incluyen valores HDR, bordes, transiciones de radio y una muestra roja que distingue la luminancia AP1 de la Rec.709.
