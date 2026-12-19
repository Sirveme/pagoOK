"""Modelos SQLAlchemy del webhook de notificaciones."""
from sqlalchemy import Column, Integer, String, Boolean, Text, ForeignKey, Numeric, DateTime, BigInteger, JSON
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.admin.db import Base


class Dispositivo(Base):
    __tablename__ = "dispositivo"
    id = Column(Integer, primary_key=True)
    empresa_id = Column(Integer, ForeignKey("empresa.id", ondelete="CASCADE"), nullable=False)
    token = Column(String(64), unique=True, nullable=False)
    nombre = Column(String(100), nullable=False)
    modelo = Column(String(100))
    activo = Column(Boolean, default=True)
    ultimo_ping = Column(DateTime)
    total_notificaciones = Column(Integer, default=0)
    creado_en = Column(DateTime, server_default=func.now())
    # Aviso de caída por WhatsApp: cuándo se avisó que el celular dejó de
    # conectar. NULL = sin caída avisada; se limpia al volver a conectarse.
    # Garantiza "un solo aviso por caída" y persiste entre reinicios.
    alerta_caida_en = Column(DateTime)
    # zWeb-21: desde cuándo el celular reporta el lector de notificaciones
    # desconectado o el permiso de notificaciones denegado (lo fija el
    # heartbeat; NULL cuando vuelve a estar bien). Es el inicio del incidente
    # para el aviso por WhatsApp. sql/avisos_desconexion_2026-12.sql
    sin_escucha_desde = Column(DateTime(timezone=True))
    # Último pago que el SERVIDOR capturó desde las notificaciones de este
    # equipo (se escribe en /notificaciones/inbound al parsear un pago).
    # Distinto de device_estado_actual.ultimo_pago_bancario, que es lo que la
    # app dice haber visto. Sirve para detectar equipos "verdes" que llevan
    # mucho sin capturar nada (incidente 06-11-2026). NULL = aún ninguno.
    ultimo_pago_capturado = Column(DateTime)
    # Auto-registro (aditivo): identidad de la instalación + telemetría básica.
    instalacion_id = Column(String(64))
    manufacturer = Column(String(50))
    android_version = Column(String(20))
    app_version = Column(String(30))
    # --- Multi-empresa (opcionales; las apps 1.5.x viejas no los envían) ---
    consentimiento_version = Column(String(20))
    consentimiento_fecha = Column(DateTime(timezone=True))
    pais = Column(String(2))
    bancos_declarados = Column(JSON().with_variant(JSONB(), "postgresql"))
    nivel_equipo = Column(String(20))
    egresos_activo = Column(Boolean)
    # RAM total que informa Android, en MB (algo menor que la comercial).
    # NULL = la app no la envía. sql/ram_dispositivo_2026-12.sql
    ram_total_mb = Column(Integer)
    # zWeb-23 (sql/avisos_wa_aceptacion_2026-12.sql). alias: nombre que le pone
    # el dueño en el panel (ej. "Caja 1"); `nombre` sigue siendo marca y modelo.
    alias = Column(String(30))
    # Registro viejo de un teléfono que se volvió a vincular (app/services/celulares.py).
    reemplazado_por = Column(Integer, ForeignKey("dispositivo.id", ondelete="SET NULL"))
    reemplazado_en = Column(DateTime(timezone=True))

    empresa = relationship("Empresa")

    def nombre_visible(self, estado=None) -> str:
        """El mismo nombre en el panel, en /admin y en los avisos: "Caja 1
        (Xiaomi)" si el dueño le puso nombre; si no, marca y modelo.
        `estado` (DeviceEstadoActual) completa la marca de los equipos viejos."""
        if self.alias:
            marca = (self.manufacturer or getattr(estado, "manufacturer", None) or "").strip()
            return f"{self.alias} ({marca})" if marca else self.alias
        return self.nombre or self.modelo or getattr(estado, "modelo", None) or "tu celular"


class NotificacionRaw(Base):
    __tablename__ = "notificacion_raw"
    id = Column(Integer, primary_key=True)
    empresa_id = Column(Integer, ForeignKey("empresa.id", ondelete="CASCADE"), nullable=False)
    dispositivo_id = Column(Integer, ForeignKey("dispositivo.id"))
    package_app = Column(String(200))
    titulo = Column(Text)
    texto = Column(Text)
    sbn_key = Column(String(200))
    timestamp_celular = Column(BigInteger)
    timestamp_servidor = Column(DateTime, server_default=func.now())
    estado_parseo = Column(String(20), default="pendiente")
    metodo_detectado = Column(String(20))
    error_parseo = Column(Text)


class PagoDetectado(Base):
    __tablename__ = "pago_detectado"
    id = Column(Integer, primary_key=True)
    empresa_id = Column(Integer, ForeignKey("empresa.id", ondelete="CASCADE"), nullable=False)
    notificacion_raw_id = Column(Integer, ForeignKey("notificacion_raw.id", ondelete="CASCADE"))
    metodo = Column(String(20), nullable=False)
    monto = Column(Numeric(12, 2), nullable=False)
    moneda = Column(String(3), default="PEN")
    titular = Column(Text)
    titular_corto = Column(String(50))
    codigo_operacion = Column(String(30))
    banco = Column(String(50))
    # ingreso = pago recibido; egreso = pago enviado desde el celular del titular
    tipo = Column(String(10), default="ingreso", nullable=False, server_default="ingreso")
    recibido_en = Column(DateTime, server_default=func.now())
    consumido = Column(Boolean, default=False)
    consumido_en = Column(DateTime)
    venta_id = Column(Integer)
    # --- API pública v1 (aditivo): reclamo por un consumidor externo ---
    # Independiente de `consumido` (que lo usa la PWA Caja interna).
    reclamado_por = Column(Integer, ForeignKey("cuenta_api.id", ondelete="SET NULL"))
    reclamado_en = Column(DateTime)
    # zWeb-23: marca ÚNICA de reclamo, la ponen TODOS los caminos (API: Club,
    # alerta.pe, Facturalo…; panel; planes de PagoOK). Producto + orden. Con
    # valor = el pago ya tiene dueño y nadie más lo puede usar.
    reclamo_producto = Column(String(150))
    reclamo_orden = Column(String(150))
    # 3 dígitos del aviso de Yape ("El cód. de seguridad es: 135"). No todos los
    # avisos de Yape lo traen.
    codigo_seguridad = Column(String(3))
    # --- Detección de cuentas propias (aditivo) ---
    # Sugerencia calculada AL RECIBIR: el titular parece una cuenta del dueño.
    # NUNCA cambia el `tipo` por sí solo; requiere confirmación manual del usuario.
    posible_interno = Column(Boolean, default=False, nullable=False, server_default="false")
    # NULL = sin revisar | 'confirmado_interno' | 'confirmado_externo'
    confirmacion_usuario = Column(String(20), default=None)
    # El parser no pudo clasificar ingreso/egreso con certeza (guardado como
    # 'ingreso' por defecto, marcado para revisión).
    tipo_incierto = Column(Boolean, default=False, nullable=False, server_default="false")
    # --- Pago de prueba (zWeb-09) ---
    # true SOLO para el aviso que genera el botón "Simular pago de prueba" de la
    # app (contrato del inbound). Un pago de prueba NUNCA sale en la API pública
    # (consultar/listar), nunca se marca como usado, nunca dispara pago.confirmado
    # ni push, y NO cuenta para reportes de negocio, cupos ni tarifa. Se ve en el
    # panel con la etiqueta "PRUEBA".
    es_prueba = Column(Boolean, default=False, nullable=False, server_default="false")
    # --- Egresos (zWeb-05). `tipo` ya es la dirección (ingreso | egreso) ---
    # envio_billetera | transferencia_enviada | consumo_tarjeta | retiro_cajero |
    # pago_servicio | cargo_recurrente | otro_egreso. NULL en ingresos.
    tipo_egreso = Column(String(25))
    tarjeta_ultimos4 = Column(String(4))  # nunca el número completo (tarjeta o cuenta)
    # --- Canal de correo (zWeb-06) ---
    # notificacion (celular) | correo (alerta del banco reenviada por el cliente)
    origen = Column(String(12), nullable=False, default="notificacion", server_default="notificacion")
    destino = Column(String(40))  # a dónde se envió (Yape, Interbank, Plin...), si el aviso lo dice


# Co-registro del destino del FK `reclamado_por -> cuenta_api.id`.
# PagoDetectado declara ese FK, así que la tabla `cuenta_api` (modelo CuentaApi)
# DEBE estar en el mismo metadata/registry ANTES de resolver el FK (DDL/flush).
# Sin esto, `cuenta_api` solo se registraba como efecto colateral de importar la
# API v1 (app/api/publica_v1.py); si la ingesta resolvía el FK sin ese import,
# rompía con NoReferencedTableError y NINGÚN pago se guardaba. Import al final
# para evitar ciclos (models_cuenta no depende de este módulo).
from app.api.models_cuenta import CuentaApi  # noqa: E402,F401
