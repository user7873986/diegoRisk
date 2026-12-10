import joblib
import numpy as np
import pandas as pd

SCA_MODEL_PATH = "../models/sca_model.joblib"
SAST_MODEL_PATH = "../models/sast_model.joblib"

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
        self.columnas_modelo = bundle["columnas_modelo"]
        self.columnas_continuas = bundle["columnas_continuas"]
        self.columnas_lenguaje = bundle["columnas_lenguaje"]
        self.clases = bundle["clases"]

    def predecir(
        self,
        Lenguaje: str,
        num_deps: float,
        edad_anios: float,
        contributors: int,
        edad_paquete_anios: float
    ) -> dict:
        fila = {col: 0.0 for col in self.columnas_modelo}
        fila["num_deps"] = max(0.0, float(num_deps))
        fila["edad_anios"] = max(0.0, float(edad_anios))
        fila["contributors"] = max(0.0, float(contributors))
        fila["edad_paquete_anios"] = max(0.0, float(edad_paquete_anios))

        # Buscar coincidencia exacta o sin distinguir mayúsculas
        mapa_langs = {lang.lower(): lang for lang in self.columnas_lenguaje}
        lang_key = str(Lenguaje).strip().lower()

        if lang_key in mapa_langs:
            fila[mapa_langs[lang_key]] = 1.0
        elif "Unknown" in fila:
            fila["Unknown"] = 1.0

        df_entrada = pd.DataFrame([fila])[self.columnas_modelo]
        df_entrada[self.columnas_continuas] = self.scaler.transform(
            df_entrada[self.columnas_continuas]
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
        self.clases = bundle.get("clases", ["Sin issues", "Media/Baja", "Alta/Crítica"])
        self.usar_log1p = bundle.get("usar_log1p", True)

        booster_features = self.modelo.get_booster().feature_names
        self.columnas_modelo = bundle.get("columnas_modelo") or list(booster_features)
        self.columnas_continuas = bundle.get("columnas_continuas") or [
            c for c in self.columnas_modelo if c != "language"
        ]
        self.categorias_lenguaje = bundle.get(
            "categorias_lenguaje", CATEGORIAS_LENGUAJE_SAST
        )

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

        # Emparejar el lenguaje con las categorías nativas de XGBoost
        # Si llega un lenguaje fuera de las 18 categorías, pasa como NaN (XGBoost lo gestiona solo)
        mapa_langs = {lang.lower(): lang for lang in self.categorias_lenguaje}
        lang_val = mapa_langs.get(str(language).strip().lower(), None)

        df_entrada = pd.DataFrame([fila])
        df_entrada["language"] = pd.Categorical(
            [lang_val], categories=self.categorias_lenguaje
        )
        df_entrada = df_entrada[self.columnas_modelo]

        cols_scaler = (
            list(self.scaler.feature_names_in_)
            if self.scaler is not None and hasattr(self.scaler, "feature_names_in_")
            else self.columnas_continuas
        )
        df_entrada[cols_scaler] = df_entrada[cols_scaler].astype(float)

        if self.usar_log1p:
            df_entrada[cols_scaler] = np.log1p(df_entrada[cols_scaler])

        if self.scaler is not None:
            df_entrada[cols_scaler] = self.scaler.transform(df_entrada[cols_scaler])

        pred_idx = int(self.modelo.predict(df_entrada)[0])
        probs = self.modelo.predict_proba(df_entrada)[0]

        return {
            "prediccion": self.clases[pred_idx],
            "probabilidades": {
                self.clases[i]: round(float(probs[i]) * 100, 2)
                for i in range(len(self.clases))
            },
        }