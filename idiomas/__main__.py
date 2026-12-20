"""python -m idiomas toca | mirar | procesar | publicar | diagnostico

Lo que se escribe a mano al lanzar el workflow (el vídeo, la portada limpia) se lee del evento de GitHub
(GITHUB_EVENT_PATH) y no de variables de entorno: Actions enseña el `env:` de cada paso en el registro público,
y un vídeo oculto pedido por error no debe salir ahí."""
import argparse
import json
import os
import sys

from . import entregar, principal, youtube


def entradas():
    try:
        with open(os.environ.get("GITHUB_EVENT_PATH", ""), encoding="utf-8") as f:
            return (json.load(f) or {}).get("inputs") or {}
    except (OSError, ValueError):
        return {}


def main():
    a = argparse.ArgumentParser(prog="idiomas")
    a.add_argument("modo", choices=["toca", "mirar", "procesar", "publicar", "diagnostico"])
    a.add_argument("--video", default="")
    a.add_argument("--idiomas", default="")
    a.add_argument("--portada-limpia", default="")
    a.add_argument("--estado", default="_estado/estado.json")
    a.add_argument("--trabajo", default="trabajo")
    a.add_argument("--a-mano", action="store_true", help="pedido a mano: avisa si no vale y admite vídeos largos")
    x = a.parse_args()
    conf = principal.cargar_conf()
    ent = entradas()
    if x.modo == "diagnostico":
        # (el vídeo, opcional, también del evento; y solo si tiene pinta de id: nunca otra cosa al registro)
        sys.exit(0 if principal.diagnostico(conf, youtube.id_de(x.video or ent.get("video"))) else 1)
    if x.modo == "toca":
        # Qué vídeo procesar en este trabajo: el pedido a mano (solo si vale: público, del canal…) o el siguiente
        # pendiente. Solo un id que vale llega a los pasos siguientes (y a sus registros)
        if (ent.get("modo") or "mirar") == "procesar":
            vid = youtube.id_de(ent.get("video"))
            if not vid:
                entregar.mandar("🌍 Para procesar hace falta el enlace o el id del vídeo.")
                vid = ""
            else:
                vs = youtube.videos(youtube.token_acceso(), [vid])
                motivo = youtube.motivo_no_vale(vs[0] if vs else None, conf, a_mano=True)
                if motivo:
                    print(f"[toca] el vídeo pedido no vale: {motivo}")
                    entregar.mandar(f"🌍 No saco idiomas de https://youtu.be/{vid}: {motivo}.")
                    vid = ""
            principal.salida_github("video", vid)
            principal.salida_github("a_mano", "1" if vid else "")
        else:
            principal.salida_github("video", principal.mirar(conf, x.estado))
        return
    if x.modo == "mirar":
        principal.salida_github("video", principal.mirar(conf, x.estado))
        return
    vid = youtube.id_de(x.video)
    if not vid:
        sys.exit("falta --video (id o enlace de YouTube)")
    if x.modo == "publicar":
        ok = principal.publicar(conf, x.estado, vid, x.trabajo)
        sys.exit(0 if ok or ok is None else 1)
    idiomas = x.idiomas or (ent.get("idiomas") if x.a_mano else "") or ""
    limpia = x.portada_limpia or (ent.get("portada_limpia") if x.a_mano else "") or ""
    ok = principal.procesar(conf, x.estado, vid, x.trabajo,
                            [i.strip() for i in idiomas.split(",") if i.strip()] or None, limpia, a_mano=x.a_mano)
    # En rojo en Actions si no llegó el paquete; None = nada que hacer (sin proxy en una ronda automática, o ya en
    # marcha en otro trabajo): en verde, para no mandar correos de fallo cada 3 h con el OMV apagado
    sys.exit(0 if ok or ok is None else 1)


if __name__ == "__main__":
    main()
