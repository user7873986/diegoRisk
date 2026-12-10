from crawlerSAST import SASTCrawler
from crawlerSCA import SCACrawler
from predictor import SASTPredictor, SCAPredictor


def main():
    opcion = input("¿Qué análisis quieres realizar? (1: SCA / 2: SAST): ").strip().lower()
    url = input("Introduce el link del repo: ").strip()

    if opcion in ("1", "sca"):
        print("Realizando análisis SCA...")
        crawler = SCACrawler()
        predictor = SCAPredictor()

        datos = crawler.obtener_datos(url)
        for clave, valor in datos.items():
            print(f"  {clave}: {valor}")

        resultado = predictor.predecir(**datos)
        print(f"\nResultado SCA: {resultado}")

    elif opcion in ("2", "sast"):
        print("Realizando análisis SAST...")
        crawler = SASTCrawler()
        predictor = SASTPredictor()

        datos = crawler.obtener_datos(url)
        for clave, valor in datos.items():
            print(f"  {clave}: {valor}")

        resultado = predictor.predecir(**datos)
        print(f"\nResultado SAST: {resultado}")

    else:
        print("Opción no válida. Elige 1 (SCA) o 2 (SAST).")


if __name__ == "__main__":
    main()