from crawlerSCA import SCACrawler
from predictor import VeriRiskSCAPredictor

def main():
    predictor = VeriRiskSCAPredictor()
    crawlerSca = SCACrawler()

    print("Realizando analisis SCA....")
    url = input("Introduce el link del repo")



    lenguaje,num_deps,antiguedad_repo_anos,contribuidores,edad_paquete_anos = crawlerSca.obtener_datos(url)

    print(f"Lenguaje: {lenguaje} ")
    print(f"{num_deps} dependencias")
    print(f"{antiguedad_repo_anos} antiguedad en años del repositorio")
    print(f"{contribuidores} contribuidores")
    print(f"{edad_paquete_anos} edad media de los paquete")

    resultado = predictor.predecir(
        Lenguaje=lenguaje,
        num_deps=num_deps,
        edad_anios=antiguedad_repo_anos,
        contributors=contribuidores,
        edad_paquete_anios=edad_paquete_anos
    )

    print(f"{resultado}")


if __name__ == "__main__":
    main()