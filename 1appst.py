import streamlit as st
import pathlib
import datetime
import re
import asyncio
import gc
import platform
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed

import edge_tts
import requests
from pydub import AudioSegment
from langdetect import DetectorFactory
DetectorFactory.seed = 0

st.set_page_config(page_title="Traductor Profesional", page_icon="🎙️", layout="wide")
st.title("🎙️ Traductor Profesional v3.0 (Web)")

# ============================================================
# CARPETAS
# ============================================================
if platform.system() == "Linux":
    BASE_DIR = pathlib.Path("/tmp/audios_traducidos")
else:
    BASE_DIR = pathlib.Path.home() / "Downloads" / "audios_traducidos"
OUT_DIR = BASE_DIR
TEMP_DIR = OUT_DIR / "temp_fragments"
OUT_DIR.mkdir(parents=True, exist_ok=True)
TEMP_DIR.mkdir(parents=True, exist_ok=True)

# ============================================================
# CONSTANTES
# ============================================================
EDGE_VOICES = {
    "🇪🇸 España - Ximena (Mujer)":  {"code": "es-ES-XimenaNeural",  "lang": "es"},
    "🇪🇸 España - Álvaro (Hombre)":  {"code": "es-ES-AlvaroNeural",  "lang": "es"},
    "🇲🇽 México - Dalia (Mujer)":    {"code": "es-MX-DaliaNeural",   "lang": "es"},
    "🇺🇸 US - Jenny (Mujer)":        {"code": "en-US-JennyNeural",   "lang": "en"},
    "🇬🇧 UK - Sonia (Mujer)":        {"code": "en-GB-SoniaNeural",   "lang": "en"},
    "🇫🇷 Francés - Denise":          {"code": "fr-FR-DeniseNeural",  "lang": "fr"},
    "🇩🇪 Alemán - Katja":            {"code": "de-DE-KatjaNeural",   "lang": "de"},
    "🇮🇹 Italiano - Elsa":           {"code": "it-IT-ElsaNeural",    "lang": "it"},
    "🇵🇹 Portugués - Francisca":     {"code": "pt-PT-FranciscaNeural","lang": "pt"},
    "🇯🇵 Japonés - Nanami":          {"code": "ja-JP-NanamiNeural",  "lang": "ja"},
    "🇨🇳 Chino - Xiaoxiao":          {"code": "zh-CN-XiaoxiaoNeural","lang": "zh"},
}
TRANSLATION_LANGS = {
    "🇪🇸 Español": "es", "🇺🇸 Inglés": "en", "🇫🇷 Francés": "fr",
    "🇩🇪 Alemán": "de", "🇮🇹 Italiano": "it", "🇵🇹 Portugués": "pt",
    "🇯🇵 Japonés": "ja", "🇨🇳 Chino": "zh-CN",
}

# ============================================================
# LIMPIADOR DEFINITIVO (Barrido Universal + Reparación)
# ============================================================
class LimpiadorTranscripciones:
    @classmethod
    def limpiar(cls, texto: str):
        if not texto:
            return "", 0
            
        eliminados = 0
        
        # 1. Quitar la frase final típica
        texto, n = re.subn(r'Sincronizar con el tiempo del v[ií]deo', '', texto, flags=re.IGNORECASE)
        eliminados += n
        
        # 2. Separar timestamps pegados
        texto = re.sub(
            r'\b(segundos?|minutos?|minuto|mins?|segs?)(?=[A-Za-zÁÉÍÓÚÑáéíóúñ])', 
            r'\1 ', texto, flags=re.IGNORECASE
        )
        
        # 3. Dividir en párrafos y limpiar inicio
        parrafos = texto.split('\n')
        parrafos_limpios = []
        
        for parrafo in parrafos:
            parrafo = parrafo.strip()
            if not parrafo:
                continue
                
            patron_inicio = re.compile(
                r'^(?:'
                r'\[?\d{1,2}:\d{2,3}(?::\d{2,3})?\]?\s*'
                r'|'
                r'\b(?:uto|minutos?|mins?)\s*(?:y\s*)?(?:\d+\s*)?(?:(?:segundos?|segs?|s)\s*)?' 
                r'|'
                r'\b\d+(?:\.\d+)?\s*(?:segundos?|segs?|s|minutos?|mins?|milligs?|m)?\s*' 
                r'|'
                r'\b(?:uto|minutos?|mins?|segundos?|segs?)\s*' 
                r'|'
                r'\by\s*' 
                r')+',
                re.IGNORECASE
            )
            
            nuevo_parrafo, n_borrados = patron_inicio.subn('', parrafo, count=1)
            
            if nuevo_parrafo.strip():
                eliminados += n_borrados
                parrafos_limpios.append(nuevo_parrafo.strip())

        # 4. Unir los párrafos
        texto_final = ' '.join(parrafos_limpios)
        
        # 5. BARRIDO UNIVERSAL (Atrapa timestamps en medio del texto)
        # Busca números seguidos de "segundos" o "minutos" y los elimina
        patron_medio = re.compile(
            r'\b\d+\s*(?:segundos?|minutos?|mins?|milligs?)\b',
            re.IGNORECASE
        )
        texto_final, n_medio = patron_medio.subn('', texto_final)
        eliminados += n_medio

        # 6. REPARACIÓN ORTOGRÁFICA
        reparaciones = {
            r'\bmin\s+eral(es)?\b': r'mineral\1',
            r'\bmin\s+d\b': r'mind',
            r'\bmin\s+erals\b': r'minerals',
            r'\bmillig\b': r'milligrams',
            r'\bmilligs\b': r'milligrams',
            r'\bhighdose\b': r'high-dose',
            r'\bultrarocessed\b': r'ultra-processed'
        }
        for pat, rep in reparaciones.items():
            texto_final = re.sub(pat, rep, texto_final, flags=re.IGNORECASE)

        # 7. Limpieza final de espacios y puntuación
        texto_final = re.sub(r' {2,}', ' ', texto_final)
        texto_final = re.sub(r'\s+([,.;:])', r'\1', texto_final)
        texto_final = re.sub(r'([,.;:])\s*([,.;:])', r'\1', texto_final)
        texto_final = re.sub(r'^\s+|\s+$', '', texto_final)
        
        return texto_final.strip(), eliminados

# ============================================================
# TRADUCCIÓN Y AUDIO (Igual que antes)
# ============================================================
class TranslationCache:
    def __init__(self, maxsize=128):
        self._cache = OrderedDict()
        self._maxsize = maxsize
    def get(self, k):
        if k in self._cache:
            self._cache.move_to_end(k)
            return self._cache[k]
        return None
    def put(self, k, v):
        self._cache[k] = v
        if len(self._cache) > self._maxsize:
            self._cache.popitem(last=False)

_tcache = TranslationCache()

def translate_text(text, src, tgt):
    if not text or not text.strip() or src == tgt:
        return text
    key = f"{src}:{tgt}:{hash(text[:200])}:{len(text)}"
    c = _tcache.get(key)
    if c is not None:
        return c
    try:
        r = requests.get("https://translate.googleapis.com/translate_a/single",
                         params={'client': 'gtx', 'sl': src, 'tl': tgt, 'dt': 't', 'q': text}, timeout=30)
        r.raise_for_status()
        out = ''.join(i[0] for i in r.json()[0] if i[0])
        _tcache.put(key, out)
        return out
    except Exception as e:
        st.warning(f"⚠️ Error en traducción: {e}")
        return text

def dividir_texto(texto, max_chars=3000):
    if not texto:
        return []
    if len(texto) <= max_chars:
        return [texto]
    oraciones = re.split(r'(?<=[.!?;:])\s+|\n+', texto)
    frags, buf, blen = [], [], 0
    for o in oraciones:
        o = o.strip()
        if not o:
            continue
        if blen + len(o) + 1 > max_chars and buf:
            frags.append(' '.join(buf))
            buf, blen = [o], len(o)
        else:
            buf.append(o)
            blen += len(o) + 1
    if buf:
        frags.append(' '.join(buf))
    return frags

def traducir_texto_largo(texto, src, tgt, progress_cb=None):
    if not texto or src == tgt:
        return texto
    frags = dividir_texto(texto, 3500)
    if not frags:
        return texto
    res = [None] * len(frags)
    with ThreadPoolExecutor(max_workers=min(4, len(frags))) as ex:
        fut = {ex.submit(translate_text, f, src, tgt): i for i, f in enumerate(frags)}
        done = 0
        for fu in as_completed(fut):
            res[fut[fu]] = fu.result()
            done += 1
            if progress_cb:
                progress_cb(done, len(frags))
    return " ".join(r for r in res if r)

def generar_audio_sync(texto, voz_nombre, progress_bar=None, status_text=None):
    info = EDGE_VOICES.get(voz_nombre)
    if not info:
        return None, "Voz no encontrada"
    frags = dividir_texto(texto, 2500)
    total = len(frags)
    if total == 0:
        return None, "Sin texto"

    for f in TEMP_DIR.glob("frag_*.mp3"):
        try: f.unlink()
        except OSError: pass

    archivos = []
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    for i, fr in enumerate(frags):
        if not fr.strip():
            continue
        tmp = TEMP_DIR / f"frag_{i:04d}.mp3"
        try:
            loop.run_until_complete(edge_tts.Communicate(fr, info["code"]).save(str(tmp)))
            if tmp.exists() and tmp.stat().st_size > 500:
                archivos.append((i, tmp))
        except Exception as e:
            st.warning(f"⚠️ Fragmento {i}: {e}")
        if progress_bar:
            progress_bar.progress((i + 1) / total)
        if status_text:
            status_text.text(f"🎙️ Generando fragmento {i+1}/{total}")
    loop.close()

    if not archivos:
        return None, "No se generó audio"

    archivos.sort(key=lambda x: x[0])
    orden = [a[1] for a in archivos]

    try:
        segs = [AudioSegment.from_mp3(str(a)) for a in orden]
        combined = segs[0]
        for s in segs[1:]:
            combined += s
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        out = OUT_DIR / f"audio_completo_{ts}.mp3"
        combined.export(str(out), format="mp3", bitrate="128k")
        del segs, combined
        gc.collect()
        for f in TEMP_DIR.glob("frag_*.mp3"):
            try: f.unlink()
            except OSError: pass
        return out, None
    except Exception as e:
        return None, f"Error al combinar: {e}"

# ============================================================
# INTERFAZ GRÁFICA
# ============================================================
tab1, tab2 = st.tabs(["🧹 Fase 1 — Limpiar", "🌐 Fase 2 — Traducir y Audio"])

with tab1:
    st.subheader("Pega tu transcripción con timestamps")
    
    col1, col2, col3 = st.columns(3)
    with col1:
        if st.button("📄 Cargar ejemplo", use_container_width=True):
            st.session_state['orig_text'] = (
                "8:168 minutos y 16 segundosfor the true cornerstones of health.\n"
                "But 5 segundos today, we're going to look at a trace mineral.\n"
                "Now, your body needs zinc in much smaller amounts."
            )
            st.rerun()
    with col2:
        if st.button("🧹 LIMPIAR TIMESTAMPS", use_container_width=True, type="primary"):
            if st.session_state.get('orig_text', '').strip():
                limpio, n = LimpiadorTranscripciones.limpiar(st.session_state['orig_text'])
                st.session_state['texto_limpio'] = limpio
                st.success(f"✅ {n} marcas eliminadas y texto reparado")
            else:
                st.warning("El panel de texto original está vacío.")
    with col3:
        if st.button("🗑️ Borrar original", use_container_width=True):
            st.session_state['orig_text'] = ""
            st.session_state['texto_limpio'] = ""
            st.rerun()

    st.text_area(
        "Texto original:",
        height=200,
        key="orig_text",
        placeholder="Pega aquí tu texto con timestamps..."
    )

    if 'texto_limpio' in st.session_state and st.session_state['texto_limpio']:
        st.divider()
        st.subheader("✨ Texto limpio")
        
        col_btn1, col_btn2 = st.columns(2)
        with col_btn1:
            if st.button("🗑️ Limpiar panel", use_container_width=True):
                st.session_state['texto_limpio'] = ""
                st.rerun()
        with col_btn2:
            st.download_button(
                "💾 Descargar .txt",
                st.session_state['texto_limpio'],
                file_name=f"texto_limpio_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.txt",
                mime="text/plain",
                use_container_width=True
            )

        st.text_area("Resultado:", st.session_state['texto_limpio'], height=150, disabled=True)

with tab2:
    if 'texto_limpio' not in st.session_state or not st.session_state['texto_limpio'].strip():
        st.info("Primero debes limpiar un texto en la Fase 1 para poder traducirlo.")
    else:
        st.subheader("Configuración")
        col1, col2 = st.columns(2)
        with col1:
            src_name = st.selectbox("Idioma original:", list(TRANSLATION_LANGS.keys()), index=0)
            src = TRANSLATION_LANGS[src_name]
        with col2:
            voz = st.selectbox("Voz / Idioma destino:", list(EDGE_VOICES.keys()), index=0)

        if st.button("🔄 TRADUCIR", use_container_width=True, type="primary"):
            prog = st.progress(0)
            status = st.empty()
            def cb(done, total):
                prog.progress(done / total)
                status.text(f"🌐 Traduciendo {done}/{total}")
            trad = traducir_texto_largo(st.session_state['texto_limpio'], src, EDGE_VOICES[voz]["lang"], cb)
            st.session_state['texto_traducido'] = trad
            prog.empty()
            status.success("✅ Traducción completada")

        if 'texto_traducido' in st.session_state and st.session_state['texto_traducido']:
            st.divider()
            st.subheader("🌐 Texto traducido")
            
            col_trad_btn1, col_trad_btn2 = st.columns(2)
            with col_trad_btn1:
                if st.button("🗑️ Limpiar panel traducido", use_container_width=True):
                    st.session_state['texto_traducido'] = ""
                    st.rerun()
            with col_trad_btn2:
                st.download_button(
                    "💾 Descargar .txt traducido",
                    st.session_state['texto_traducido'],
                    file_name=f"texto_traducido_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.txt",
                    mime="text/plain",
                    use_container_width=True
                )
            
            st.text_area("Resultado:", st.session_state['texto_traducido'], height=150, disabled=True)

            if st.button("🎤 GENERAR AUDIO", use_container_width=True, type="primary"):
                prog = st.progress(0)
                status = st.empty()
                status.text("🎙️ Iniciando generación...")
                audio_path, err = generar_audio_sync(
                    st.session_state['texto_traducido'], voz, prog, status)
                prog.empty()
                if err:
                    status.error(f"❌ {err}")
                else:
                    status.success(f"✅ Audio generado: {audio_path.name}")
                    with open(audio_path, "rb") as f:
                        st.audio(f.read(), format="mp3")
                        st.download_button("⬇️ Descargar MP3", f,
                                           file_name=audio_path.name,
                                           mime="audio/mpeg")