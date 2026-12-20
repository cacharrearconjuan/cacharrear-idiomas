#!/usr/bin/env python3
"""Mezcla a tres bandas de estado.json cuando dos trabajos lo guardan a la vez (la ronda automática y un
pedido a mano, por ejemplo).

    python3 mezclar.py base.json mio.json suyo.json > mezclado.json

base = lo que había al empezar; mio = lo que deja este trabajo; suyo = lo que hay ahora en la rama.
Gana el lado que cambió algo. Si cambiaron los dos: los diccionarios se mezclan por clave, «vistos» se
junta (sin orden), «actualizado» y «desde» se quedan con la fecha más reciente, «intentos» con el mayor, y
un vídeo que uno de los dos dejó «hecho» sigue hecho (sin error ni reintento pendiente). En lo demás gana «mio».
Si «mio» o «suyo» no se pueden leer, falla: un «{}» haría creer que el otro lo borró todo.
"""
import json
import sys

FALTA = object()


def _es_lista_de_ideas(*listas):
    return all(isinstance(x, list) and all(isinstance(i, dict) and "n" in i for i in x) for x in listas)


MONOTONOS = {"intentos"}   # contadores que solo crecen: gana el mayor
FECHAS_MAX = {"actualizado", "desde"}   # fechas ISO que solo avanzan
LISTAS_CONJUNTO = {"vistos"}   # sin orden: se suman los añadidos de los dos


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
        if _es_lista_de_ideas(mio, suyo, b):
            pb, pm, ps = ({i["n"]: i for i in x} for x in (b, mio, suyo))
            out, extra = [], []
            for n in sorted(set(pm) | set(ps) | set(pb)):
                if n not in pb and n in pm and n in ps and (pm[n].get("inicio"), pm[n].get("fin")) != (
                        ps[n].get("inicio"), ps[n].get("fin")):
                    out.append(ps[n])                   # dos ideas nuevas distintas con el mismo número:
                    extra.append(dict(pm[n]))           # no se funden; la mía va al final con otro número
                    continue
                v = mezclar(pb.get(n, FALTA), pm.get(n, FALTA), ps.get(n, FALTA))
                if v is not FALTA:
                    out.append(v)
            for i in extra:
                i["n"] = max(x["n"] for x in out) + 1
                out.append(i)
            return out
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
