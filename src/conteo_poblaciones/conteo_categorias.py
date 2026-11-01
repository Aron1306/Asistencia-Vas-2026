import requests
import json
import re
import pandas as pd
import argparse
import time
import unicodedata


OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "gemma4:12b"

COLUMNAS_PROYECTO = [
    "Beneficios para la UCR",
    "Beneficios para la población",
    "Beneficiarios según propuesta de proyecto",
    "Población"
]


def construir_proyecto(fila):
    partes = []

    for columna in COLUMNAS_PROYECTO:
        valor = fila[columna]

        if pd.notna(valor) and str(valor).strip():
            partes.append(f"{columna}: {valor}")

    return "\n".join(partes)


def cargar_categorias(ruta):
    """
    Lee el JSON de categorías y devuelve {nombre: {"descripcion", "etiquetas"}}.
    Las etiquetas sin categoría (territorios/comunidades) se ignoran.
    """
    with open(ruta, "r", encoding="utf-8") as archivo:
        config = json.load(archivo)

    categorias = config["categorias"]

    for nombre, info in categorias.items():
        if not info.get("descripcion", "").strip():
            raise ValueError(
                f'La categoría "{nombre}" no tiene descripción en el JSON.'
            )

    return categorias


def cargar_prompt(ruta):
    with open(ruta, "r", encoding="utf-8") as archivo:
        return archivo.read()


def crear_prompt(plantilla, categoria, descripcion, proyecto):
    return (
        plantilla
        .replace("<<<CATEGORIA>>>", categoria)
        .replace("<<<DESCRIPCION>>>", descripcion)
        .replace("<<<PROYECTO>>>", proyecto)
    )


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
    respuesta = respuesta.strip()

    if respuesta.startswith("```"):
        respuesta = re.sub(r"^```(?:json)?\s*", "", respuesta)
        respuesta = re.sub(r"\s*```$", "", respuesta)

    return respuesta.strip()


def procesar_respuesta(respuesta):
    """
    Formato esperado: {"cumple": true} o {"cumple": false}
    """
    datos = json.loads(limpiar_respuesta_json(respuesta))

    if not isinstance(datos, dict) or not isinstance(datos.get("cumple"), bool):
        raise ValueError('La respuesta no contiene "cumple" como true/false.')

    return datos["cumple"]

def procesar_territorios(respuesta):
    datos = json.loads(limpiar_respuesta_json(respuesta))

    lista = datos.get("territorios") if isinstance(datos, dict) else None
    if not isinstance(lista, list):
        raise ValueError('La respuesta no contiene "territorios" como lista.')

    return [str(t).strip() for t in lista if str(t).strip()]


def normalizar(texto):
    """Minúsculas y sin tildes"""
    texto = unicodedata.normalize("NFD", texto.lower().strip())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


def frecuencia(parte, total):
    return round(parte / total, 4) if total > 0 else None


def main():
    inicio = time.perf_counter()

    parser = argparse.ArgumentParser(
        description="Cuenta cuántos proyectos de cada distrito/territorio "
                    "encajan con la categoría Puente a la que pertenece."
    )

    parser.add_argument("--excel", default="proyectos_clasificados.xlsx",
                        help="Excel de entrada con las columnas 1/0 por etiqueta.")
    parser.add_argument("--debug", type=int, default=0,
                        help="Cantidad de proyectos a procesar. 0 = todos.")
    parser.add_argument("--salida", default="conteo_categorias.xlsx",
                        help="Excel de salida con los conteos.")
    parser.add_argument("--prompt", default="prompt_categorias.txt",
                        help="Archivo con el prompt.")
    parser.add_argument("--categorias", default="territorios_por_categoria.json",
                        help="JSON con categorías, descripciones y etiquetas.")
    parser.add_argument("--prompt-territorios", default="prompt_territorios.txt",
                    help="Prompt para encontrar territorios no listados.")
    parser.add_argument("--modo", choices=["categorias", "territorios", "todo"],
                    default="todo",
                    help="Qué proceso correr: categorias, territorios o todo.")
    parser.add_argument("--excel-original", default="proyectos_originales.xlsx",
                    help="Excel original, sin asignaciones, para buscar territorios no listados.")
    parser.add_argument("--saltar-fila", type=int, default=1,
                    help="Fila a saltar en el Excel original (-1 = ninguna).")

    args = parser.parse_args()

    hacer_categorias = args.modo in ("categorias", "todo")
    hacer_territorios = args.modo in ("territorios", "todo")

    plantilla_prompt = cargar_prompt(args.prompt) if hacer_categorias else ""
    categorias = cargar_categorias(args.categorias)

    df = None
    if hacer_categorias:
        print(f"Leyendo Excel clasificado: {args.excel}")
        df = pd.read_excel(args.excel, skiprows=[1])
        if args.debug > 0:
            df = df.head(min(args.debug, len(df))).copy()

    df_original = None
    if hacer_territorios:
        print(f"Leyendo Excel original: {args.excel_original}")
        saltar = [args.saltar_fila] if args.saltar_fila >= 0 else None
        df_original = pd.read_excel(args.excel_original, skiprows=saltar)
        if args.debug > 0:
            df_original = df_original.head(min(args.debug, len(df_original))).copy()

    # Solo se usan las etiquetas del JSON que existan como columna en el Excel
    columnas = {nombre: [] for nombre in categorias}
    for nombre, info in (categorias.items() if hacer_categorias else []):
        columnas[nombre] = [e for e in info["etiquetas"] if e in df.columns]
        faltan = len(info["etiquetas"]) - len(columnas[nombre])
        if faltan:
            print(f'AVISO: {faltan} etiquetas de "{nombre}" no están como columna en el Excel.')

    filas_presencia = []
    for nombre, cols in columnas.items():
        total = int((df[cols] == 1).sum().sum()) if cols else 0
        filas_presencia.append({
            "Categoría": nombre,
            "Total de presencias de territorios": total
        })

    presencia = pd.DataFrame(filas_presencia)

    # cumple[categoria][indice] = True/False (si hubo error, no se guarda)
    cumple = {nombre: {} for nombre in categorias}
    errores = {nombre: 0 for nombre in categorias}

    # Cada proyecto se evalúa una vez por categoría, solo si tiene
    # al menos una etiqueta marcada que pertenezca a esa categoría.
    pendientes = {}
    for nombre, cols in columnas.items():
        mascara = (df[cols] == 1).any(axis=1) if cols else pd.Series(False, index=(df.index if df is not None else []))
        pendientes[nombre] = list(df.index[mascara]) if hacer_categorias else []

    total_consultas = sum(len(v) for v in pendientes.values())
    print(f"Consultas a realizar: {total_consultas}\n")

    hecho = 0
    for nombre, indices in pendientes.items():
        descripcion = categorias[nombre]["descripcion"]

        for indice in indices:
            hecho += 1
            print(f"[{hecho}/{total_consultas}] {nombre} - proyecto {indice}")

            proyecto = construir_proyecto(df.loc[indice])

            if not proyecto.strip():
                continue

            prompt = crear_prompt(plantilla_prompt, nombre, descripcion, proyecto)

            try:
                cumple[nombre][indice] = procesar_respuesta(preguntar_ollama(prompt))
            except Exception as error:
                errores[nombre] += 1
                print(f"  ERROR: {error}")

    # Territorios mencionados en los proyectos que no están en el JSON
    plantilla_terr = cargar_prompt(args.prompt_territorios) if hacer_territorios else ""

    lista_actual = sorted({
        e.split(":")[-1].strip()
        for info in categorias.values()
        for e in info["etiquetas"]
    })
    texto_territorios = "\n".join(f"- {t}" for t in lista_actual)
    conocidos = {normalizar(t) for t in lista_actual}

    conteo_nuevos = {}
    nombres_originales = {}

    print("\nBuscando territorios no listados...")
    lista_errores = []
    total_terr = len(df_original) if hacer_territorios else 0
    for n, indice in enumerate(df_original.index if hacer_territorios else [], start=1):
        print(f"[{n}/{total_terr}] territorios - proyecto {indice}")
        proyecto = construir_proyecto(df_original.loc[indice])

        if not proyecto.strip():
            continue

        prompt = (
            plantilla_terr
            .replace("<<<PROYECTO>>>", proyecto)
            .replace("<<<TERRITORIOS>>>", texto_territorios)
        )

        try:
            encontrados = procesar_territorios(preguntar_ollama(prompt))
        except Exception as error:
            lista_errores.append((indice, str(error)))
            print(f"  ERROR [{n}/{total_terr}] proyecto {indice}: {error}")
            continue

        for t in set(encontrados):
            clave = normalizar(t)
            if clave and clave not in conocidos:
                conteo_nuevos[clave] = conteo_nuevos.get(clave, 0) + 1
                nombres_originales.setdefault(clave, t)

    no_listados = pd.DataFrame(
        sorted(
            ((nombres_originales[k], v) for k, v in conteo_nuevos.items()),
            key=lambda x: -x[1]
        ),
        columns=["Territorio no listado", "Presencias"]
    )

    resumen_no_listados = pd.DataFrame([
        {"Métrica": "Territorios distintos no listados", "Valor": len(conteo_nuevos)},
        {"Métrica": "Total de presencias (proyecto-territorio)", "Valor": sum(conteo_nuevos.values())},
    ])

    # Conteos por categoría y por etiqueta
    filas_etiqueta = []
    filas_categoria = []

    for nombre, cols in columnas.items():
        evaluados = set(cumple[nombre])
        positivos = {i for i, v in cumple[nombre].items() if v}

        for etiqueta in cols:
            con_etiqueta = set(df.index[df[etiqueta] == 1]) & evaluados
            if not con_etiqueta:
                continue
            si = len(con_etiqueta & positivos)
            filas_etiqueta.append({
                "Categoría": nombre,
                "Etiqueta": etiqueta,
                "Proyectos con la etiqueta": len(con_etiqueta),
                "Proyectos que encajan con la categoría": si,
                "Frecuencia relativa": frecuencia(si, len(con_etiqueta))
            })

        filas_categoria.append({
            "Categoría": nombre,
            "Proyectos evaluados (únicos)": len(evaluados),
            "Proyectos que encajan": len(positivos),
            "Frecuencia relativa": frecuencia(len(positivos), len(evaluados)),
            "Errores": errores[nombre]
        })

    por_etiqueta = pd.DataFrame(filas_etiqueta)
    por_categoria = pd.DataFrame(filas_categoria)

    if not por_etiqueta.empty:
        por_etiqueta = por_etiqueta.sort_values(
            ["Categoría", "Proyectos con la etiqueta"],
            ascending=[True, False]
        )

    if hacer_categorias and not por_etiqueta.empty:
        encajan = (
            por_etiqueta.groupby("Categoría")["Proyectos que encajan con la categoría"]
            .sum()
            .rename("Presencias de territorios que encajan")
        )
        presencia = presencia.merge(encajan, on="Categoría", how="left")
        presencia["Presencias de territorios que encajan"] = (
            presencia["Presencias de territorios que encajan"].fillna(0).astype(int)
        )
        presencia["Frecuencia relativa"] = presencia.apply(
            lambda f: frecuencia(
                f["Presencias de territorios que encajan"],
                f["Total de presencias de territorios"]
            ),
            axis=1
        )

    with pd.ExcelWriter(args.salida) as writer:
        if hacer_categorias:
            por_categoria.to_excel(writer, sheet_name="Total por categoría", index=False)
            por_etiqueta.to_excel(writer, sheet_name="Por etiqueta", index=False)
            presencia.to_excel(writer, sheet_name="Presencia por categoría", index=False)
        if hacer_territorios:
            no_listados.to_excel(writer, sheet_name="Territorios no listados", index=False)
            resumen_no_listados.to_excel(writer, sheet_name="Resumen no listados", index=False)

    duracion = time.perf_counter() - inicio
    if hacer_categorias:
        print("\n" + por_categoria.to_string(index=False))
    print(f"\nResultado guardado en: {args.salida}")
    print(f"Tiempo total: {int(duracion // 3600):02d}:{int(duracion % 3600 // 60):02d}:{duracion % 60:05.2f}")
    
    if hacer_territorios:
        if lista_errores:
            print(f"\nHubo {len(lista_errores)} errores en la búsqueda de territorios:")
            for idx, err in lista_errores:
                print(f"  - proyecto {idx}: {err}")
        else:
            print("\nSin errores en la búsqueda de territorios.")

if __name__ == "__main__":
    main()
