import joblib
import numpy as np
import pandas as pd

SCA_MODEL_PATH = "../models/sca_model_lg.joblib"
SAST_MODEL_PATH = "../models/sast_model_lg.joblib"

CATEGORIAS_LENGUAJE_SAST = [
    "ASP.NET", "C", "C#", "C++", "Dart", "Go", "Java", "JavaScript",
    "Kotlin", "Objective-C", "Objective-C++", "PHP", "Python", "Ruby",
    "Scala", "Swift", "TypeScript", "Vue",
]


class SCAPredictor:
    def __init__(self, bundle_path = SCA_MODEL_PATH):
        bundle = joblib.load(bundle_path)
        self.modelo = bundle["modelo"]
        self.scaler = bundle["scaler"]
        self.ohe_lenguaje = bundle["ohe_lenguaje"]
        self.columnas_modelo = bundle["columnas_modelo"]
        self.columnas_continuas = bundle["columnas_continuas"]
        self.columna_lenguaje = bundle["columna_lenguaje"]
        self.columnas_lenguaje = [
            c for c in self.columnas_modelo if c not in self.columnas_continuas
        ]
        self.usa_log1p = bundle.get("usa_log1p", False)
        self.clases = bundle["clases"]

    def predecir(
        self,
        Lenguaje: str,
        num_deps: float,
        edad_anios: float,
        contributors: int,
        edad_paquete_anios: float = 0.0
    ) -> dict:
        fila = {
            "num_deps": max(0.0, float(num_deps)),
            "edad_anios": max(0.0, float(edad_anios)),
            "contribuidores": max(0.0, float(contributors)),
        }

        mapa_langs = {
            str(cat).lower(): cat for cat in self.ohe_lenguaje.categories_[0]
        }
        lang_raw = str(Lenguaje).strip()
        lang_val = mapa_langs.get(lang_raw.lower(), lang_raw)
        ohe_vals = self.ohe_lenguaje.transform(
            pd.DataFrame({self.columna_lenguaje: [lang_val]})
        )[0]
        for col, val in zip(self.columnas_lenguaje, ohe_vals):
            fila[col] = float(val)

        df_entrada = pd.DataFrame([fila])[self.columnas_modelo]
        if self.usa_log1p:
            df_entrada[self.columnas_continuas] = np.log1p(
                df_entrada[self.columnas_continuas]
            )
        df_entrada[self.columnas_continuas] = self.scaler.transform(
            df_entrada[self.columnas_continuas].to_numpy()
        )

        pred_idx = int(self.modelo.predict(df_entrada)[0])
        probs = self.modelo.predict_proba(df_entrada)[0]

        return {
            "prediccion": self.clases[pred_idx],
            "probabilidades": {
                self.clases[i]: round(float(probs[i]) * 100, 2)
                for i in range(len(self.clases))
            }
        }


class SASTPredictor:
    def __init__(self, bundle_path = SAST_MODEL_PATH):
        bundle = joblib.load(bundle_path)
        self.modelo = bundle["modelo"]
        self.scaler = bundle.get("scaler")
        self.ohe_lenguaje = bundle["ohe_lenguaje"]
        self.columnas_modelo = bundle["columnas_modelo"]
        self.columnas_continuas = bundle["columnas_continuas"]
        self.columna_lenguaje = bundle["columna_lenguaje"]
        self.columnas_lenguaje = [
            c for c in self.columnas_modelo if c not in self.columnas_continuas
        ]
        self.usa_log1p = bundle.get("usa_log1p", True)
        self.clases = bundle.get("clases", ["Sin issues", "Media/Baja", "Alta/Crítica"])

    def predecir(
        self,
        language: str,
        large_file_count: float,
        todo_count: float,
        deprecated_count: float,
        pct_comentarios: float,
        tamano_mb: float,
        todo_10k_loc: float,
        colab_10k_loc: float,
        large_files_10k_loc: float,
        deprecated_10k_loc: float,
        long_lines_10k_loc: float,
        commits_dia: float,
        blank_lines_10k_loc: float,
        avg_loc_file: float,
        num_dependencias: float,
        estrellas: float,
        ratio_forks_estrellas: float,
        ratio_colab_estrellas: float,
        branches: float,
    ) -> dict:
        fila = {
            "large_file_count": max(0.0, float(large_file_count)),
            "todo_count": max(0.0, float(todo_count)),
            "deprecated_count": max(0.0, float(deprecated_count)),
            "pct_comentarios": max(0.0, float(pct_comentarios)),
            "tamano_mb": max(0.0, float(tamano_mb)),
            "todo_10k_loc": max(0.0, float(todo_10k_loc)),
            "colab_10k_loc": max(0.0, float(colab_10k_loc)),
            "large_files_10k_loc": max(0.0, float(large_files_10k_loc)),
            "deprecated_10k_loc": max(0.0, float(deprecated_10k_loc)),
            "long_lines_10k_loc": max(0.0, float(long_lines_10k_loc)),
            "commits_dia": max(0.0, float(commits_dia)),
            "blank_lines_10k_loc": max(0.0, float(blank_lines_10k_loc)),
            "avg_loc_file": max(0.0, float(avg_loc_file)),
            "num_dependencias": max(0.0, float(num_dependencias)),
            "estrellas": max(0.0, float(estrellas)),
            "ratio_forks_estrellas": max(0.0, float(ratio_forks_estrellas)),
            "ratio_colab_estrellas": max(0.0, float(ratio_colab_estrellas)),
            "branches": max(0.0, float(branches)),
        }

        mapa_langs = {
            str(cat).lower(): cat for cat in self.ohe_lenguaje.categories_[0]
        }
        lang_raw = str(language).strip()
        lang_val = mapa_langs.get(lang_raw.lower(), lang_raw)
        ohe_vals = self.ohe_lenguaje.transform(
            pd.DataFrame({self.columna_lenguaje: [lang_val]})
        )[0]
        for col, val in zip(self.columnas_lenguaje, ohe_vals):
            fila[col] = float(val)

        df_entrada = pd.DataFrame([fila])[self.columnas_modelo]
        df_entrada[self.columnas_continuas] = df_entrada[self.columnas_continuas].astype(float)

        if self.usa_log1p:
            df_entrada[self.columnas_continuas] = np.log1p(
                df_entrada[self.columnas_continuas]
            )

        if self.scaler is not None:
            df_entrada[self.columnas_continuas] = self.scaler.transform(
                df_entrada[self.columnas_continuas].to_numpy()
            )

        pred_idx = int(self.modelo.predict(df_entrada)[0])
        probs = self.modelo.predict_proba(df_entrada)[0]

        return {
            "prediccion": self.clases[pred_idx],
            "probabilidades": {
                self.clases[i]: round(float(probs[i]) * 100, 2)
                for i in range(len(self.clases))
            },
        }