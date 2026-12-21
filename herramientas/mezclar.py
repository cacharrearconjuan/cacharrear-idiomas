#!/usr/bin/env python3
"""Mezcla a tres bandas de estado.json cuando dos trabajos lo guardan a la vez (la ronda automática y un
pedido a mano, por ejemplo).

    python3 mezclar.py base.json mio.json suyo.json > mezclado.json

base = lo que había al empezar; mio = lo que deja este trabajo; suyo = lo que hay ahora en la rama.
Gana el lado que cambió algo. Si cambiaron los dos: los diccionarios se mezclan por clave, «vistos» se
junta (sin orden), igual que «idiomas», «doblados», «portadas», «titulos» y «subtitulos», «actualizado» y «desde» se quedan con la fecha más reciente, «intentos» con el mayor, y
un vídeo que uno de los dos dejó «hecho» sigue hecho (sin error ni reintento pendiente). En lo demás gana «mio».
Si «mio» o «suyo» no se pueden leer, falla: un «{}» haría creer que el otro lo borró todo.
"""
import json
import sys

FALTA = object()


MONOTONOS = {"intentos"}   # contadores que solo crecen: gana el mayor
FECHAS_MAX = {"actualizado", "desde"}   # fechas ISO que solo avanzan
LISTAS_CONJUNTO = {"vistos", "idiomas", "doblados", "portadas", "titulos", "subtitulos", "espanol", "corregidos"}   # sin orden: se suman


def mezclar(base, mio, suyo, clave=None):
    if mio == base:
        return suyo
    if suyo == base or suyo == mio:
        return mio
    if clave in MONOTONOS and isinstance(mio, int) and isinstance(suyo, int):
        return max(mio, suyo)
    if clave in FECHAS_MAX and isinstance(mio, str) and isinstance(suyo, str):
        return max(mio, suyo)
    # Una lista tipo conjunto que un lado borró entera cuenta como vacía (no se pierden los añadidos del otro)
    if (clave in LISTAS_CONJUNTO and (mio is FALTA or suyo is FALTA)
            and isinstance(mio if mio is not FALTA else suyo, list)):
        res = mezclar(base if isinstance(base, list) else [], [] if mio is FALTA else mio,
                      [] if suyo is FALTA else suyo, clave)
        return res if res else FALTA
    if isinstance(mio, dict) and isinstance(suyo, dict):
        b = base if isinstance(base, dict) else {}
        out = {}
        for k in list(suyo) + [k for k in mio if k not in suyo] + [k for k in b if k not in suyo and k not in mio]:
            v = mezclar(b.get(k, FALTA), mio.get(k, FALTA), suyo.get(k, FALTA), k)
            if v is not FALTA:
                out[k] = v
        # Un vídeo que un trabajo entregó no vuelve a «esperando» ni a «error» por lo que guardó el otro
        if "hecho" in (mio.get("estado"), suyo.get("estado")) and "estado" in out:
            out["estado"] = "hecho"
            out.pop("error", None)
            out.pop("reintentar_en", None)
        return out
    if isinstance(mio, list) and isinstance(suyo, list):
        b = base if isinstance(base, list) else []
        if clave not in LISTAS_CONJUNTO:
            return mio
        # Listas tipo conjunto: se respetan los borrados de cada lado y se suman los añadidos de ambos
        quitados_mios = [x for x in b if x not in mio]
        return [x for x in suyo if x not in quitados_mios] + [x for x in mio if x not in b and x not in suyo]
    return mio


def main():
    datos = []
    for k, ruta in enumerate(sys.argv[1:4]):
        try:
            with open(ruta, encoding="utf-8") as f:
                datos.append(json.load(f))
        except (OSError, ValueError) as ex:
            if k:                                   # base vacía vale (todo es nuevo); mio o suyo, no
                sys.exit(f"no puedo leer {ruta}: {ex}")
            datos.append({})
    json.dump(mezclar(*datos), sys.stdout, ensure_ascii=False, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
