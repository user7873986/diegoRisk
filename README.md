# Análisis de vulnerabilidades utilizando aprendizaje automático (diegoRisk)

## 1. Descripción y objetivos del proyecto

diegoRisk es una herramienta de análisis de software basada en machine learning diseñada para estimar el nivel de riesgo de seguridad de un repositorio público de GitHub a partir únicamente de su enlace URL.

El objetivo principal es ofrecer una evaluación rápida, automatizada y sin necesidad de clonar localmente el código fuente, dividiendo el análisis en dos dimensiones complementarias:

- **SCA (Software Composition Analysis):** Evalúa el riesgo que se pueden encontrar en las dependencias de terceros, madurez del proyecto, actividad de colaboradores y antigüedad media de los paquetes.
- **SAST (Static Application Security Testing):** Evalúa la calidad estructural, mantenibilidad y deuda técnica del código fuente propio a partir de las características de los propios archivos como el tamaño, uso de comentarios o funciones obsoletas.


## 2. Arquitectura y funcionamiento

El sistema funciona íntegramente en memoria y sigue un flujo en tres etapas:

### 1) Extracción de métricas (Crawlers)

- `src/crawlerSCA.py` (`SCACrawler`): Consulta la API REST de GitHub, descarga el archivo comprimido del repositorio en memoria (`io.BytesIO`), analiza los ficheros manifest (`package.json`, `requirements.txt`, `pom.xml`, `Cargo.toml`, `go.mod`, etc.) o el grafo SBOM, y consulta las APIs de los registros de paquetes para calcular las 5 variables de entrada SCA.
- `src/crawlerSAST.py` (`SASTCrawler`): Analiza en memoria todos los archivos de código fuente soportados del repositorio para extraer 19 métricas estructurales, ratios de actividad y conteos de imports.

### 2) Preparación (`src/predictor.py`)

- Carga los modelos entrenados serializados en `models/` (`.joblib`), que contienen tanto el estimador LightGBM como el `MinMaxScaler` y el esquema exacto de columnas one-hot del lenguaje.
- Transforma los datos crudos devueltos por los crawlers y devuelve la clasificación de riesgo junto con el desglose de probabilidades.

### 3) Predicción y resultados finales (`src/main.py`)

- Punto de entrada principal que recibe la URL del repositorio, invoca a los extractores y muestra los resultados de la evaluación.


## 3. Modelos usados

Los modelos en los que se apoya la predicción se han entrenado previamente, y han obtenido las siguientes métricas de eficacia:

### Métricas del modelo de SCA (Usa LightGBM)

- **Dataset:** `training110000continuous.csv` (110.000 filas, 4 numéricas + 11 lenguajes)
- **Accuracy Train / Test:** 88.47% / 87.61%
- **F1-macro:** 0.6399
- **AUC-ROC (OvR):** 0.9315

### Métricas del modelo de SAST (Emplea XGBoost)

- **Dataset:** `sast_training110000continuous.csv` (110.000 filas, 19 variables de entrada)
- **Accuracy Train / Test:** 84.14% / 78.77%
- **F1-macro:** 0.5514
- **AUC-ROC (OvR):** 0.8591


## 4. Estructura del proyecto

```text
diegoRisk/
├── models/
│   └── sca_model.joblib       # Modelo LightGBM + Scaler entrenado para SCA
│                              # (Pendiente: añadir sast_model.joblib)
├── src/
│   ├── crawlerSAST.py         # Clase SASTCrawler (extracción de 19 métricas)
│   ├── crawlerSCA.py          # Clase SCACrawler (extracción de 5 métricas)
│   ├── main.py                # Script principal de ejecución y pruebas
│   └── predictor.py           # Módulo de carga de modelos e inferencia
├── LICENSE                    # Licencia del proyecto
├── pyproject.toml             # Metadatos y configuración del proyecto Python
├── README.md                  # Documentación del proyecto
├── requirements.txt           # Dependencias de Python
└── uv.lock                    # Archivo de bloqueo de dependencias (uv)
```


## 5. Requisitos e instalación en local

### Requisitos previos

- Python 3.11 (recomendado).
- Conexión a Internet (para consultar la API de GitHub y repositorios públicos).
- URL de un repositorio a auditar.

### Paso 1: Clonar el repositorio y acceder a la carpeta

```bash
git clone https://github.com/user7873986/diegoRisk.git
cd diegoRisk
```

### Paso 2: Crear entorno virtual e instalar dependencias

**Opción A — Usando `uv` (recomendado, usa `uv.lock`):**

```bash
uv sync
```

**Opción B — Usando `pip` estándar:**

```bash
python -m venv .venv

# En Windows:
.venv\Scripts\activate

# En Linux / macOS:
source .venv/bin/activate

pip install -r requirements.txt
```


## 6. Cómo ejecutar el proyecto

Ejecución desde el repositorio clonado:

```bash
python src/main.py
```