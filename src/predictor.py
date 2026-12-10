from pathlib import Path
import joblib
import pandas as pd

MODEL_PATH = "../models/sca_model.joblib"


class VeriRiskSCAPredictor:
    def __init__(self, bundle_path = MODEL_PATH):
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