"""python -m idiomas toca | mirar | procesar | publicar | diagnostico

Lo que se escribe a mano al lanzar el workflow (el vídeo y los idiomas) se lee del evento de GitHub
(GITHUB_EVENT_PATH) y no de variables de entorno: Actions enseña el `env:` de cada paso en el registro público.
Un vídeo en Oculto pedido a mano (modo discreto) no pasa a los pasos siguientes por su id sino como «_oculto»: cada
paso vuelve a leer el id del evento y lo enmascara (::add-mask::) antes de nada. Si es la ronda la que sigue con uno que
se quedó a medias (transcripciones largas), el evento no lo lleva: «toca» pasa su id sellado y atado a esta ejecución
(`--sigue`), y se abre igual que el paquete.

`--paquete`: con «procesar», deja lo preparado en ese archivo, cifrado (paquete.py), y borra la carpeta; con «publicar»,
lo saca de ahí. Así van en dos máquinas distintas, y la que tiene la clave de edición no instala nada."""
import argparse
import json
import os
import shutil
import sys

from . import entregar, paquete, principal, youtube


def entradas():
    try:
        with open(os.environ.get("GITHUB_EVENT_PATH", ""), encoding="utf-8") as f:
            return (json.load(f) or {}).get("inputs") or {}
    except (OSError, ValueError):
        return {}


def _contexto_sigue():
    return "sigue|" + os.environ.get("GITHUB_RUN_ID", "")


def _ronda(conf, ruta_estado):
    """El vídeo de la ronda automática; si solo le faltan títulos, sin Tailscale, proxy ni ffmpeg. Si no hay ninguno, el
    que esté en Oculto con la transcripción a medias."""
    vid = principal.mirar(conf, ruta_estado)
    if not vid:
        try:
            oculto = principal.oculto_a_medias(conf, ruta_estado)
            if oculto:
                principal.salida_github("sigue", paquete.sellar({"id": oculto}, _contexto_sigue(), 256))
                principal.salida_github("oculto", "1")
                principal.salida_github("video", "_oculto")
                principal.salida_github("solo_titulos", "")
                return
        except Exception as ex:  # noqa: BLE001 (es de un vídeo oculto: ni traza ni datos; en la próxima ronda, otra vez)
            print(f"[toca] fallo al mirar lo que quedó a medias ({type(ex).__name__})")
    principal.salida_github("video", vid)
    x = (principal.cargar(ruta_estado)["videos"].get(vid) or {}) if vid else {}
    principal.salida_github("solo_titulos", "1" if x.get("pendientes_titulos") else "")


def main():
    a = argparse.ArgumentParser(prog="idiomas")
    a.add_argument("modo", choices=["toca", "mirar", "procesar", "publicar", "diagnostico"])
    a.add_argument("--video", default="")
    a.add_argument("--idiomas", default="")
    a.add_argument("--estado", default="_estado/estado.json")
    a.add_argument("--trabajo", default="trabajo")
    a.add_argument("--paquete", default="", help="archivo cifrado entre «procesar» y «publicar»")
    a.add_argument("--sigue", default="", help="con --video=_oculto: el id sellado, si lo retoma la ronda")
    a.add_argument("--a-mano", action="store_true", help="pedido a mano: avisa si no vale y admite vídeos largos")
    a.add_argument("--solo-titulos", action="store_true", help="procesar: solo títulos y descripciones (sin audio)")
    a.add_argument("--solo-edicion", action="store_true", help="diagnóstico: solo la clave de edición")
    a.add_argument("--sin-edicion", action="store_true", help="diagnóstico: todo menos la clave de edición")
    x = a.parse_args()
    conf = principal.cargar_conf()
    ent = entradas()
    if x.modo == "diagnostico":
        # (el vídeo, opcional, también del evento; y solo si tiene pinta de id: nunca otra cosa al registro)
        parte = "edicion" if x.solo_edicion else "resto" if x.sin_edicion else "todo"
        sys.exit(0 if principal.diagnostico(conf, youtube.id_de(x.video or ent.get("video")), parte) else 1)
    if x.modo == "toca":
        # Qué vídeo procesar en este trabajo: el pedido a mano (solo si vale: público, del canal…) o el siguiente
        # pendiente. Solo un id que vale llega a los pasos siguientes (y a sus registros)
        if (ent.get("modo") or "mirar") == "procesar":
            vid, oculto = youtube.id_de(ent.get("video")), False
            solo = str(ent.get("solo_titulos") or "").lower() in ("1", "true")
            if not vid:
                entregar.mandar("🌍 Para procesar hace falta el enlace o el id del vídeo.")
            else:
              try:
                vs = youtube.videos(youtube.token_acceso(), [vid])
                v = vs[0] if vs else None
                motivo = youtube.motivo_no_vale(v, conf, a_mano=True, permitir_oculto=True, solo_titulos=solo)
                if motivo:
                    print(f"[toca] el vídeo pedido no vale: {motivo}")
                    entregar.mandar(f"🌍 No saco idiomas de https://youtu.be/{vid}: {motivo}.")
                    vid = ""
                elif v["privacidad"] in ("unlisted", "private") or v.get("emision") == "upcoming":
                    oculto = True               # (hasta aquí nada ha escrito el id)
                    principal.enmascarar(vid)
                    principal.enmascarar(v["titulo"])
                    print("[toca] vídeo no público pedido a mano: modo discreto (ni id ni título en el registro)")
              except Exception as ex:  # noqa: BLE001 (un pedido puede ser un vídeo oculto: ni traza ni datos)
                print(f"[toca] fallo al mirar el vídeo pedido ({type(ex).__name__})")
                entregar.mandar(f"⚠️ 🌍 No he podido mirar el vídeo pedido ({type(ex).__name__}). Pídelo otra vez.")
                sys.exit(1)
            principal.salida_github("video", "_oculto" if oculto else vid)
            principal.salida_github("a_mano", "1" if vid else "")
            principal.salida_github("oculto", "1" if oculto else "0")
            principal.salida_github("solo_titulos", "1" if (vid and solo) else "")
        else:
            _ronda(conf, x.estado)
        return
    if x.modo == "mirar":
        principal.salida_github("video", principal.mirar(conf, x.estado))
        return
    oculto, retoma = x.video == "_oculto", False
    if oculto:                                      # (el id de verdad, solo del evento o sellado, y enmascarado ya)
        retoma = bool(x.sigue) and ent.get("modo") != "procesar"
        if retoma:
            ent = {}                                # (en una ronda, lo demás del evento no va con este vídeo)
            try:
                vid = youtube.id_de(paquete.abrir_sello(x.sigue, _contexto_sigue()).get("id"))
            except (paquete.FalloPaquete, AttributeError):
                vid = ""
        else:
            vid = youtube.id_de(ent.get("video"))
        principal.enmascarar(vid)
    else:
        vid = youtube.id_de(x.video)
    if not vid:
        sys.exit("falta --video (id o enlace de YouTube)")
    idiomas = x.idiomas or (ent.get("idiomas") if (x.a_mano or oculto) else "") or ""
    contexto = "_oculto" if oculto else vid
    salida = os.path.join(x.trabajo, "salida", contexto)
    try:
        if x.modo == "publicar":
            if x.paquete:
                try:
                    paquete.abrir(x.paquete, salida, contexto)
                except paquete.FalloPaquete as ex:   # (sin nada del vídeo: solo el porqué)
                    print(f"[publicar] no publico nada: {ex}")
                    if oculto:
                        entregar.mandar("⚠️ 🌍 🔒 Preparé los idiomas del vídeo oculto, pero no he podido publicarlos: "
                                        f"{ex}. Pídelo otra vez.")
                    else:                           # (la ronda lo reintenta)
                        principal._fallo(vid, x.estado, str(ex), conf, print)
                    sys.exit(1)
            ok = principal.publicar(conf, x.estado, vid, x.trabajo, oculto=oculto, solo_titulos_cli=x.solo_titulos)
        else:
            ok = principal.procesar(conf, x.estado, vid, x.trabajo,
                                    [i.strip() for i in idiomas.split(",") if i.strip()] or None,
                                    a_mano=x.a_mano or oculto, oculto=oculto,
                                    forzar_solo_titulos=x.solo_titulos or str(ent.get("solo_titulos") or "").lower()
                                    in ("1", "true"), retoma=retoma)
            if ok and x.paquete:
                paquete.cerrar(salida, x.paquete, contexto)
                shutil.rmtree(salida, ignore_errors=True)   # (en claro no queda nada en esta máquina)
                principal.salida_github("paquete", "1")
    except Exception as ex:  # noqa: BLE001
        if not oculto:
            raise
        # Vídeo oculto: ni el error entero ni la traza al registro público (podrían citar su texto); solo el tipo,
        # y el aviso al grupo privado
        print(f"[{x.modo}] (oculto): fallo inesperado ({type(ex).__name__})")
        try:
            principal.quitar_parcial(x.estado, vid)
        except Exception:  # noqa: BLE001 (caduca solo)
            pass
        entregar.mandar(f"⚠️ 🌍 🔒 Fallo inesperado con el vídeo oculto ({x.modo}): {type(ex).__name__}. "
                        "Pídelo otra vez; si se repite, mira el código.")
        sys.exit(1)
    # En rojo en Actions si no llegó el paquete; None = nada que hacer (sin proxy en una ronda automática, o ya en
    # marcha en otro trabajo): en verde, para no mandar correos de fallo cada 3 h con el OMV apagado
    sys.exit(0 if ok or ok is None else 1)


if __name__ == "__main__":
    main()
