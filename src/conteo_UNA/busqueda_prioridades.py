import requests
import json
import re
import sys
import pandas as pd
import argparse
import time


OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "gemma4:12b"


def cargar_json(ruta, clave):
    with open(ruta, "r", encoding="utf-8") as archivo:
        config = json.load(archivo)

    return config[clave]


def construir_proyecto(fila, columnas):
    partes = []

    for columna in columnas:
        valor = fila[columna]

        if pd.notna(valor) and str(valor).strip():
            partes.append(f"{columna}: {valor}")

    return "\n".join(partes)


def preguntar_ollama(prompt: str) -> str:
    response = requests.post(
        OLLAMA_URL,
        json={
            "model": MODEL,
            "messages": [
                {
                    "role": "user",
                    "content": prompt
                }
            ],
            "think": False,
            "stream": False,
            "options": {
                "temperature": 0,
                "seed": 42
            }
        },
        timeout=600
    )

    response.raise_for_status()

    return response.json()["message"]["content"]


def limpiar_respuesta_json(respuesta: str):
    """
    Extrae el JSON aunque Ollama lo devuelva dentro de ```json ... ```.
    """

    respuesta = respuesta.strip()

    if respuesta.startswith("```"):
        respuesta = re.sub(r"^```(?:json)?\s*", "", respuesta)
        respuesta = re.sub(r"\s*```$", "", respuesta)

    return respuesta.strip()


def cargar_prompt(ruta):
    with open(ruta, "r", encoding="utf-8") as archivo:
        return archivo.read()


def crear_prompt(plantilla, proyecto, prioridades):
    return (
        plantilla
        .replace("<<<PRIORIDADES>>>", "\n".join(prioridades))
        .replace("<<<PROYECTO>>>", proyecto)
    )


def procesar_respuesta(respuesta, prioridades_predefinidas, archivo_log):
    """
    Procesa el JSON devuelto por Ollama.

    Formato esperado:

    {
        "prioridades": [
            "G.7.1 Integrar inteligencia artificial y tecnologías emergentes."
        ],
        "justificacion": {
            "G.7.1 Integrar inteligencia artificial y tecnologías emergentes.":
                "Fragmento breve del texto que demuestra la prioridad"
        }
    }

    Las prioridades que no existan en el catálogo son ignoradas
    y registradas en el log.

    Devuelve (prioridades_proyecto, justificacion).
    """

    respuesta = limpiar_respuesta_json(respuesta)

    datos = json.loads(respuesta)

    if not isinstance(datos, dict):
        raise ValueError(
            "La respuesta de Ollama no contiene un objeto JSON."
        )

    prioridades = datos.get("prioridades")

    if prioridades is None:
        raise ValueError(
            'La respuesta JSON no contiene la clave "prioridades".'
        )

    if not isinstance(prioridades, list):
        raise ValueError(
            'La clave "prioridades" no contiene una lista.'
        )

    justificacion = datos.get("justificacion")

    if not isinstance(justificacion, dict):
        if justificacion is not None:
            archivo_log.write(
                'ADVERTENCIA: la clave "justificacion" no es '
                "un objeto. Se ignora.\n"
            )
        justificacion = {}

    prioridades_proyecto = []

    for prioridad in prioridades:

        if not isinstance(prioridad, str):
            archivo_log.write(
                "ADVERTENCIA: Ollama devolvió algo "
                "que no es texto. Se ignora.\n"
            )
            continue

        nombre = prioridad.strip()

        if not nombre:
            continue

        if nombre in prioridades_proyecto:
            continue

        if nombre not in prioridades_predefinidas:
            archivo_log.write(
                f"ADVERTENCIA: Ollama devolvió una prioridad "
                f"que no está en el catálogo: {nombre}\n"
            )
            continue

        prioridades_proyecto.append(nombre)

    return prioridades_proyecto, justificacion


def guardar_conteos(df, prioridades, ruta_salida):
    """
    Calcula los conteos a partir de las columnas binarias
    y los guarda en un archivo de texto.
    """

    with open(ruta_salida, "w", encoding="utf-8") as archivo:
        for prioridad in prioridades:
            conteo = int(df[prioridad].sum())
            archivo.write(f"{prioridad}: {conteo}\n")


def main():
    inicio = time.perf_counter()

    parser = argparse.ArgumentParser(
        description=(
            "Busca prioridades en los textos de proyectos "
            "de un Excel utilizando Ollama."
        )
    )

    parser.add_argument(
        "excel",
        help="Ruta al archivo Excel (.xlsx)"
    )

    parser.add_argument(
        "--debug",
        type=int,
        default=0,
        help="Cantidad de proyectos a procesar. 0 = todos."
    )

    parser.add_argument(
        "--salida",
        default="proyectos_prioridades.xlsx",
        help="Archivo Excel donde se guardará el resultado."
    )

    parser.add_argument(
        "--conteos",
        default="conteo_prioridades.txt",
        help="Archivo de texto donde se guardarán los conteos."
    )

    parser.add_argument(
        "--log",
        default="log.txt",
        help="Archivo de texto donde se guardará el detalle del procesamiento."
    )

    parser.add_argument(
        "--prompt",
        default="prompt.txt",
        help="Archivo de texto con el prompt a ejecutar."
    )

    parser.add_argument(
        "--catalogo",
        default="prioridades.json",
        help="Archivo JSON con las prioridades."
    )

    parser.add_argument(
        "--columnas",
        default="columnas.json",
        help="Archivo JSON con las columnas del Excel que se envían al modelo."
    )

    args = parser.parse_args()

    plantilla_prompt = cargar_prompt(args.prompt)

    prioridades_predefinidas = cargar_json(args.catalogo, "prioridades")

    columnas_proyecto = cargar_json(args.columnas, "columnas")

    print(f"Leyendo Excel: {args.excel}")

    # La primera fila es el encabezado; todas las demás son proyectos.
    df = pd.read_excel(args.excel)

    faltantes = [c for c in columnas_proyecto if c not in df.columns]

    if faltantes:
        print(
            "ERROR: estas columnas de columnas.json no existen "
            f"en el Excel: {faltantes}"
        )
        sys.exit(1)

    repetidas = [p for p in prioridades_predefinidas if p in df.columns]

    if repetidas:
        print(
            "ERROR: estas prioridades ya existen como columnas "
            f"en el Excel: {repetidas}"
        )
        sys.exit(1)

    with open(args.log, "w", encoding="utf-8") as archivo_log:

        archivo_log.write(
            f"Excel de entrada: {args.excel}\n"
        )
        archivo_log.write(
            f"Modelo: {MODEL}\n"
        )
        archivo_log.write("\n")

        total_proyectos = len(df)

        if args.debug > 0:
            cantidad = min(args.debug, total_proyectos)
            df = df.head(cantidad).copy()
        else:
            cantidad = total_proyectos

        print(f"Proyectos encontrados: {total_proyectos}")
        print(f"Proyectos a procesar: {cantidad}")
        print()

        archivo_log.write(
            f"Proyectos encontrados: {total_proyectos}\n"
        )

        archivo_log.write(
            f"Proyectos a procesar: {cantidad}\n\n"
        )

        for prioridad in prioridades_predefinidas:
            df[prioridad] = 0

        for posicion, (indice, fila) in enumerate(
            df.iterrows(),
            start=1
        ):
            print(
                f"Procesando proyecto {posicion}/{cantidad}..."
            )

            archivo_log.write("=" * 70 + "\n")
            archivo_log.write(
                f"Procesando proyecto {posicion}/{cantidad}\n"
            )
            archivo_log.write("-" * 70 + "\n")

            proyecto = construir_proyecto(fila, columnas_proyecto)

            if not proyecto.strip():
                print("  Proyecto vacío. Se omite.")

                archivo_log.write(
                    "Proyecto vacío. Se omite.\n\n"
                )
                continue

            archivo_log.write(proyecto)
            archivo_log.write("\n")
            archivo_log.write("-" * 70 + "\n")

            prompt = crear_prompt(
                plantilla_prompt,
                proyecto,
                prioridades_predefinidas
            )

            respuesta = ""

            try:
                respuesta = preguntar_ollama(prompt)

                archivo_log.write(
                    "RESPUESTA DE OLLAMA:\n"
                )
                archivo_log.write(respuesta)
                archivo_log.write("\n")

                prioridades_proyecto, justificacion = procesar_respuesta(
                    respuesta,
                    prioridades_predefinidas,
                    archivo_log
                )

                archivo_log.write("\nASIGNACIONES:\n")

                if not prioridades_proyecto:
                    archivo_log.write("(ninguna prioridad)\n")

                for prioridad in prioridades_proyecto:
                    df.at[indice, prioridad] = 1

                    evidencia = justificacion.get(
                        prioridad,
                        "(sin justificación)"
                    )

                    archivo_log.write(f"- {prioridad}\n")
                    archivo_log.write(f"    Evidencia: {evidencia}\n")

                archivo_log.write(
                    "\nRespuesta procesada correctamente.\n\n"
                )

            except json.JSONDecodeError as error:
                print(
                    "  ERROR: Ollama no devolvió JSON válido."
                )

                archivo_log.write(
                    "ERROR: Ollama no devolvió JSON válido.\n"
                )
                archivo_log.write(
                    f"Detalle: {error}\n"
                )
                archivo_log.write(
                    "Respuesta recibida:\n"
                )
                archivo_log.write(
                    respuesta
                )
                archivo_log.write("\n\n")

            except requests.RequestException as error:
                print(
                    "  ERROR de conexión con Ollama."
                )

                archivo_log.write(
                    "ERROR de conexión con Ollama.\n"
                )
                archivo_log.write(
                    f"{error}\n\n"
                )

            except Exception as error:
                print(
                    "  ERROR procesando el proyecto."
                )

                archivo_log.write(
                    "ERROR procesando el proyecto.\n"
                )
                archivo_log.write(
                    f"{error}\n\n"
                )

        df.to_excel(
            args.salida,
            index=False
        )

        guardar_conteos(
            df,
            prioridades_predefinidas,
            args.conteos
        )

        archivo_log.write("=" * 70 + "\n")
        archivo_log.write(
            "Procesamiento terminado.\n"
        )

        archivo_log.write(
            f"Excel guardado en: {args.salida}\n"
        )

        archivo_log.write(
            f"Conteos guardados en: {args.conteos}\n"
        )

        archivo_log.write(
            f"Log guardado en: {args.log}\n"
        )

        archivo_log.write("\n")
        archivo_log.write("CONTEOS:\n")

        for prioridad in prioridades_predefinidas:
            conteo = int(df[prioridad].sum())

            if conteo > 0:
                archivo_log.write(
                    f"{prioridad}: {conteo}\n"
                )

    fin = time.perf_counter()
    duracion = fin - inicio

    horas = int(duracion // 3600)
    minutos = int((duracion % 3600) // 60)
    segundos = duracion % 60

    tiempo_formateado = (
        f"{horas:02d}:{minutos:02d}:{segundos:05.2f}"
    )

    print()
    print("Procesamiento terminado.")
    print(f"Excel guardado en: {args.salida}")
    print(f"Conteos guardados en: {args.conteos}")
    print(f"Log guardado en: {args.log}")
    print(f"Tiempo total: {tiempo_formateado}")


if __name__ == "__main__":
    main()
