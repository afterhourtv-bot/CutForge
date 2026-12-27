# Ruedas de color

Añade estos nodos al arreglo `effects` de una capa o del proyecto. Los dos son compatibles con máscaras, mezcla y claves de animación.

```json
[
  {
    "op": "wheels",
    "lift": {"hue": 212, "strength": 0.08, "master": -0.01},
    "gamma": {"master": 0.06},
    "gain": {"hue": 38, "strength": 0.09, "master": 0.2}
  },
  {
    "op": "log_wheels",
    "low": -2, "high": 2, "softness": 1,
    "shadows": {"hue": 205, "strength": 0.06},
    "mids": {"master": [[0,0], [48,0.15]]},
    "highlights": {"master": -0.3}
  }
]
```

Cada rueda acepta `hue` en grados, `strength` de 0 a 1 y `master` con cero neutro. El tono avanza de rojo a amarillo, verde, cian, azul y magenta en pasos de 60°. Para una transición corta de 350° a 10°, anima de 350° a 370°. La intensidad cero deja el tono inactivo. Se pueden animar todos los parámetros numéricos.

## Primarias

La rueda `lift` desplaza los negros con pivote en blanco. Su maestro va de −1 a 1. `gamma` modifica los tonos medios mediante una potencia con signo, y su maestro va de −2 a 2. `gain` multiplica por una ganancia y permite de −6 a 6 pasos. Para un canal `x`, sin tinte, el cálculo es el siguiente.

```text
v = x + (1 − x) × lift
resultado = signo(v) × |v|^(2^(−gamma)) × 2^gain
```

La dirección cromática sale del tono HSV, restando su luminancia. La amplitud máxima por rueda es 0.18 para lift, 0.5 para gamma y 1 para gain. Tras la operación no lineal se resta el cambio de luminancia atribuible al tinte. Así se conserva el brillo decidido por los maestros.

## Rangos logarítmicos

Las ruedas `shadows`, `mids` y `highlights` permiten de −6 a 6 pasos por maestro. La selección se calcula con `log2(Y / 0.18)`, acotando únicamente el argumento del logaritmo a un mínimo positivo. `low` y `high` son los centros de transición entre rangos, de −24 a 24 pasos y en orden creciente. `softness` define el ancho total de cada transición entre 0.01 y 24 pasos. La transición es cúbica suave. Los tres pesos suman uno y mezclan los ajustes de ganancia en pasos antes de exponenciarlos. El tinte se pondera por el brillo positivo de entrada.

En ACEScg se utiliza la luminancia AP1 con pesos RGB de 0.2722287168, 0.6740817658 y 0.0536895174. En proyectos heredados se usan los pesos de señal Rec.709 de 0.2126, 0.7152 y 0.0722. En este último caso un paso duplica el valor de señal y no implica necesariamente duplicar la luz de escena. La etapa trabaja en float32 y conserva valores negativos y superiores a uno.
