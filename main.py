from datetime import datetime
from enum import Enum
from typing import Dict
import os
import requests
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

app = FastAPI(title="Chatbot Posventa + Google Sheets")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://abrahambravo075-bit.github.io"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Pega aquí la URL de tu Web App de Google Apps Script
APPS_SCRIPT_URL = os.getenv(
    "APPS_SCRIPT_URL",
    "https://script.google.com/macros/s/AKfycbzvEkze2DLLCj8xYF89nCr-0pCQVtIyF8197CIEAb754TF8i1MEFg3Ss0yEUe3g_dc0/exec"
)


class Estado(str, Enum):
    SELECCION_TIPO = "seleccion_tipo"
    PEDIR_CLIENTE = "pedir_cliente"
    PEDIR_MODELO = "pedir_modelo"
    PEDIR_FACTURA = "pedir_factura"
    PEDIR_FALLA = "pedir_falla"
    PEDIR_CONSULTA_ID = "pedir_consulta_id"
    ESCALADO = "escalado"


class MensajeEntrada(BaseModel):
    usuario_id: str
    texto: str


sesiones: Dict[str, dict] = {}

PALABRAS_ESCALAMIENTO = {
    "humano", "asesor", "coordinador", "queja", "molesto",
    "nota de credito", "reembolso", "gerente", "reclamo grave"
}


def generar_id_ticket(prefijo: str) -> str:
    marca = datetime.now().strftime("%m%d%H%M%S")
    return f"{prefijo}-{marca}"


def guardar_en_sheets(registro: dict) -> bool:
    try:
        resp = requests.post(APPS_SCRIPT_URL, json=registro, timeout=10)
        data = resp.json()
        return data.get("status") == "ok"
    except Exception as exc:
        print(f"Error guardando en Google Sheets: {exc}")
        return False


def consultar_en_sheets(ticket_id: str) -> dict:
    try:
        resp = requests.get(
            APPS_SCRIPT_URL,
            params={"id_caso": ticket_id},
            timeout=10
        )
        return resp.json()
    except Exception as exc:
        print(f"Error consultando Google Sheets: {exc}")
        return {"encontrado": False}


def requiere_escalamiento_inmediato(texto: str) -> bool:
    texto_norm = texto.lower().strip()
    return any(palabra in texto_norm for palabra in PALABRAS_ESCALAMIENTO)


def crear_ticket(usuario_id: str, datos: dict) -> dict:
    prefijo = "GAR" if datos["tipo"] == "garantia" else "LOG"
    ticket_id = generar_id_ticket(prefijo)

    falla_lower = datos["falla"].lower()
    alerta_revision = any(
        k in falla_lower for k in ["golpe", "caida", "mojado", "abierto", "roto"]
    )

    registro = {
        "id_caso": ticket_id,
        "fecha_hora": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "usuario_id": usuario_id,
        "tipo_solicitud": datos["tipo"],
        "cliente": datos["cliente"],
        "producto_modelo": datos["modelo"],
        "comprobante_ref": datos["factura"],
        "resumen_falla": datos["falla"],
        "requiere_validacion_fisica": alerta_revision,
        "estado_derivacion": (
            "Derivado a Taller Autorizado (sujeto a revisión técnica)"
            if datos["tipo"] == "garantia"
            else "Derivado a Coordinación de Posventa"
        ),
    }
    registro["guardado_sheets"] = guardar_en_sheets(registro)
    return registro


@app.post("/webhook/chat")
def procesar_mensaje(payload: MensajeEntrada):
    uid = payload.usuario_id
    texto = payload.texto.strip()

    if uid not in sesiones or texto.lower() in {"hola", "menu", "inicio", "reiniciar"}:
        sesiones[uid] = {"estado": Estado.SELECCION_TIPO, "datos": {}}
        return {
            "respuesta": (
                "Hola, soy el asistente de Posventa. Selecciona una opción:\n"
                "1. Reportar garantía o falla técnica\n"
                "2. Reportar pieza faltante o daño en entrega\n"
                "3. Consultar estado de un caso\n"
                "4. Hablar con un coordinador"
            )
        }

    sesion = sesiones[uid]
    estado = sesion["estado"]
    datos = sesion["datos"]

    if requiere_escalamiento_inmediato(texto) and estado != Estado.ESCALADO:
        sesion["estado"] = Estado.ESCALADO
        return {
            "respuesta": (
                "Entiendo tu solicitud. Estoy transfiriendo tu conversación a un "
                "Coordinador de Posventa para atención directa. Por favor indícanos "
                "tu nombre y número de factura o caso si aún no lo has compartido."
            ),
            "accion": "ESCALAR_HUMANO",
            "contexto_acumulado": datos,
        }

    if estado == Estado.SELECCION_TIPO:
        mapa_opciones = {
            "1": "garantia",
            "2": "faltante",
            "3": "consulta",
            "4": "escalar",
        }
        seleccion = mapa_opciones.get(texto)
        if not seleccion:
            return {"respuesta": "Por favor responde con un número del 1 al 4."}

        if seleccion == "consulta":
            sesion["estado"] = Estado.PEDIR_CONSULTA_ID
            return {"respuesta": "Indícame tu número de caso (ej. GAR-1216091520):"}

        if seleccion == "escalar":
            sesion["estado"] = Estado.ESCALADO
            return {
                "respuesta": (
                    "Te comunicaré con un Coordinador de Posventa. "
                    "Indícame tu nombre, empresa y motivo breve de la consulta:"
                ),
                "accion": "ESCALAR_HUMANO",
            }

        datos["tipo"] = seleccion
        sesion["estado"] = Estado.PEDIR_CLIENTE
        return {"respuesta": "Indícame tu nombre completo o razón social:"}

    if estado == Estado.PEDIR_CLIENTE:
        datos["cliente"] = texto
        sesion["estado"] = Estado.PEDIR_MODELO
        return {"respuesta": "¿Cuál es el modelo o código SKU del producto?"}

    if estado == Estado.PEDIR_MODELO:
        datos["modelo"] = texto
        sesion["estado"] = Estado.PEDIR_FACTURA
        return {"respuesta": "Ingresa el número de factura o comprobante de compra:"}

    if estado == Estado.PEDIR_FACTURA:
        datos["factura"] = texto
        sesion["estado"] = Estado.PEDIR_FALLA
        return {
            "respuesta": (
                "Describe brevemente la falla o pieza faltante "
                "(indica también si presenta golpe físico o humedad):"
            )
        }

    if estado == Estado.PEDIR_FALLA:
        datos["falla"] = texto
        ticket = crear_ticket(uid, datos)
        sesiones.pop(uid, None)

        nota_politica = (
            "\nNota: La cobertura final queda sujeta a diagnóstico técnico físico."
            if ticket["requiere_validacion_fisica"]
            else ""
        )

        return {
            "respuesta": (
                f"Caso registrado con éxito.\n"
                f"• Ticket: {ticket['id_caso']}\n"
                f"• Producto: {ticket['producto_modelo']}\n"
                f"• Factura: {ticket['comprobante_ref']}\n"
                f"• Estado: {ticket['estado_derivacion']}\n"
                f"Tiempo estimado de respuesta inicial: 24 horas hábiles.{nota_politica}"
            ),
            "ticket_generado": ticket,
        }

    if estado == Estado.PEDIR_CONSULTA_ID:
        caso = consultar_en_sheets(texto.upper())
        sesiones.pop(uid, None)
        if not caso.get("encontrado"):
            return {
                "respuesta": (
                    f"No encontré el caso {texto.upper()} en el sistema. Verifica el código "
                    "o escribe 'menu' para iniciar una nueva consulta."
                )
            }
        return {
            "respuesta": (
                f"Estado del caso {caso['id_caso']}:\n"
                f"• Cliente: {caso['cliente']}\n"
                f"• Producto: {caso['producto_modelo']}\n"
                f"• Estatus actual: {caso['estado_derivacion']}\n"
                f"• Registrado: {caso['fecha_hora']}"
            )
        }

    if estado == Estado.ESCALADO:
        registro_escalado = {
            "id_caso": generar_id_ticket("ESC"),
            "fecha_hora": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "usuario_id": uid,
            "tipo_solicitud": "escalamiento",
            "cliente": datos.get("cliente", "No especificado"),
            "producto_modelo": datos.get("modelo", "No especificado"),
            "comprobante_ref": datos.get("factura", "No especificado"),
            "resumen_falla": texto,
            "requiere_validacion_fisica": False,
            "estado_derivacion": "Escalado a Coordinador de Posventa",
        }
        guardar_en_sheets(registro_escalado)
        sesiones.pop(uid, None)
        return {
            "respuesta": (
                f"Gracias. Registramos el escalamiento con código {registro_escalado['id_caso']} "
                "para atención directa del Coordinador de Posventa."
            ),
            "accion": "NOTIFICAR_COORDINADOR",
            "ticket_generado": registro_escalado,
        }
