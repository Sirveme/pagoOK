from datetime import datetime as _datetime, timedelta, timezone as _timezone

from sqlalchemy import Column, Integer, String, Boolean, Text, ForeignKey, Numeric, DateTime
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.admin.db import Base


def _ahora_utc() -> _datetime:
    return _datetime.now(_timezone.utc)


class Pais(Base):
    __tablename__ = "pais"
    codigo = Column(String(3), primary_key=True)
    nombre = Column(String(100), nullable=False)
    moneda_codigo = Column(String(3), nullable=False)
    moneda_simbolo = Column(String(5), nullable=False)
    nombre_id_fiscal = Column(String(30), nullable=False)
    longitud_id_fiscal_min = Column(Integer)
    longitud_id_fiscal_max = Column(Integer)
    nombre_id_persona = Column(String(30))
    longitud_id_persona_min = Column(Integer)
    longitud_id_persona_max = Column(Integer)
    activo = Column(Boolean, default=True)
    orden = Column(Integer, default=0)

    tributos = relationship("Tributo", back_populates="pais")
    regimenes = relationship("RegimenTributario", back_populates="pais")


class Tributo(Base):
    __tablename__ = "tributo"
    id = Column(Integer, primary_key=True)
    pais_codigo = Column(String(3), ForeignKey("pais.codigo", ondelete="CASCADE"))
    codigo = Column(String(20), nullable=False)
    nombre = Column(String(100), nullable=False)
    tasa = Column(Numeric(7, 4), nullable=False)
    es_porcentaje = Column(Boolean, default=True)
    activo_default = Column(Boolean, default=True)

    pais = relationship("Pais", back_populates="tributos")


class RegimenTributario(Base):
    __tablename__ = "regimen_tributario"
    id = Column(Integer, primary_key=True)
    pais_codigo = Column(String(3), ForeignKey("pais.codigo", ondelete="CASCADE"))
    codigo = Column(String(20), nullable=False)
    nombre = Column(String(100), nullable=False)
    descripcion = Column(Text)
    orden = Column(Integer, default=0)

    pais = relationship("Pais", back_populates="regimenes")


class Persona(Base):
    __tablename__ = "persona"
    id = Column(Integer, primary_key=True)
    pais_codigo = Column(String(3), ForeignKey("pais.codigo"), nullable=False)
    id_fiscal = Column(String(20), nullable=False)
    nombre_completo = Column(String(200), nullable=False)
    email = Column(String(150))
    telefono = Column(String(30))
    es_duenio = Column(Boolean, default=False)
    password_hash = Column(String(255))
    pin_hash = Column(String(255))
    activa = Column(Boolean, default=True)
    bloqueada = Column(Boolean, default=False)
    intentos_fallidos = Column(Integer, default=0)
    ultimo_login = Column(DateTime)
    creada_en = Column(DateTime, server_default=func.now())
    actualizada_en = Column(DateTime, server_default=func.now())


class Empresa(Base):
    __tablename__ = "empresa"
    id = Column(Integer, primary_key=True)
    pais_codigo = Column(String(3), ForeignKey("pais.codigo"), nullable=False)
    # zWeb-14: un independiente que se registra desde la app NO tiene
    # identificador fiscal (NULL). Las empresas 'negocio' lo siguen teniendo
    # siempre (CHECK ck_empresa_id_fiscal_negocio en la BD).
    id_fiscal = Column(String(20))
    razon_social = Column(String(200), nullable=False)
    nombre_comercial = Column(String(200))
    # 'negocio' (todas las de antes: RUC, panel, código de vinculación) |
    # 'independiente' (autorregistro desde la app con el número de WhatsApp).
    tipo_empresa = Column(String(15), nullable=False, default="negocio", server_default="negocio")
    # Columna creada en zWeb-12 (sql/empresa_rubro_2026-11.sql); desde zWeb-14
    # la llena el autorregistro con una clave de app/services/registro_paises.py.
    rubro = Column(String(40))
    domicilio_fiscal = Column(Text)
    ciudad = Column(String(100))
    regimen_tributario_id = Column(Integer, ForeignKey("regimen_tributario.id"))
    forma_pago_default = Column(String(20), default="CONTADO")
    es_zona_especial = Column(Boolean, default=False)
    zona_especial_nombre = Column(String(100))
    logo_url = Column(Text)
    icono_sectorial = Column(String(50))
    slug = Column(String(60), unique=True, nullable=False)
    email_notif_bancos = Column(String(150), unique=True)
    duenio_id = Column(Integer, ForeignKey("persona.id"))
    activa = Column(Boolean, default=True)
    visible_en_testers = Column(Boolean, default=True, nullable=False)
    # ¿Permite auto-registro de dispositivos sin código de invitación?
    # Default FALSE (seguro): sin esto, la empresa exige código.
    acepta_autoregistro = Column(Boolean, default=False, nullable=False, server_default="false")
    # Cuenta de revisión de Google Play (zWeb-09): no vence, no genera alertas de
    # celular caído, no aparece en reportes de negocio ni métricas de admin, y no
    # se puede eliminar, suspender ni modificar desde el panel (igual que las
    # empresas demo). Solo debe existir UNA (el slug revision-play del seed).
    es_cuenta_revision = Column(Boolean, default=False, nullable=False, server_default="false")
    # Aviso por WhatsApp si un celular deja de escuchar pagos. Solo se envía con
    # aceptación registrada: avisar_desconexion Y avisos_wa_aceptado_en (ver
    # alerta_dispositivos.avisos_aceptados). sql/avisos_wa_aceptacion_2026-12.sql
    avisar_desconexion = Column(Boolean, default=False, nullable=False, server_default="false")
    avisos_wa_aceptado_en = Column(DateTime(timezone=True))   # UTC
    avisos_wa_numero = Column(String(20))                     # a quién se envía (quien aceptó)
    avisos_wa_origen = Column(String(20))                     # 'panel'
    avisos_wa_baja_en = Column(DateTime(timezone=True))       # última baja
    avisos_wa_ahora_no_en = Column(DateTime(timezone=True))   # respondió «Ahora no» a la tarjeta
    # --- Multi-empresa (sql/multiempresa_2026-10.sql) ---
    # `pais` del contrato = pais_codigo (ISO alfa-2). Tipo de id fiscal: RUC, RFC, NIT...
    id_fiscal_tipo = Column(String(10))
    # prueba | activa | vencida | suspendida | cortesia. Una empresa NUEVA nace en prueba
    # de 7 días; ver app/services/cuenta_empresa.py (vencimiento perezoso).
    estado_cuenta = Column(String(12), nullable=False, default="prueba")
    prueba_inicio = Column(DateTime(timezone=True), default=lambda: _ahora_utc())
    prueba_fin = Column(DateTime(timezone=True), default=lambda: _ahora_utc() + timedelta(days=7))
    prueba_ampliada = Column(Boolean, nullable=False, default=False)
    # Plan pagado (sql/planes_pagook_2026-12.sql). plan_hasta NULL en una cuenta
    # "activa" = activada a mano, sin vencimiento.
    plan_codigo = Column(String(20))
    plan_hasta = Column(DateTime(timezone=True))
    # --- sql/panel_simple_2026-12.sql ---
    # Compró días una cuenta sin vencimiento: al acabarse, vuelve a no vencer.
    vuelve_sin_vencimiento = Column(Boolean, nullable=False, default=False, server_default="false")
    # Proyecto a medida que se cobra por su propio proyecto (/admin/cuentas): sin
    # Pagar ni «Mi plan», y nunca vence por plan.
    cobro_contrato = Column(Boolean, nullable=False, default=False, server_default="false")
    # Panel con Clave API, Correo del banco y «Marcar usado».
    panel_avanzado = Column(Boolean, nullable=False, default=False, server_default="false")
    # Archivada (/admin/cuentas → Archivadas): nadie entra, sus celulares y claves no
    # sirven y no sale en estadísticas, ventas, prueba social ni /testers. No borra nada.
    archivada_en = Column(DateTime(timezone=True))
    # Interna (de PagoOK, para pruebas): fuera de estadísticas, ventas, prueba social y /testers.
    es_interna = Column(Boolean, nullable=False, default=False, server_default="false")
    creada_en = Column(DateTime, server_default=func.now())
    actualizada_en = Column(DateTime, server_default=func.now())

    pais = relationship("Pais")
    regimen = relationship("RegimenTributario")
    duenio = relationship("Persona")
    locales = relationship("Local", back_populates="empresa", cascade="all, delete-orphan")
    metodos_pago = relationship("MetodoPago", back_populates="empresa", cascade="all, delete-orphan")
    cuentas_bancarias = relationship("CuentaBancaria", back_populates="empresa", cascade="all, delete-orphan")
    config_impresion = relationship("ConfigImpresion", back_populates="empresa", uselist=False, cascade="all, delete-orphan")


class Local(Base):
    __tablename__ = "local"
    id = Column(Integer, primary_key=True)
    empresa_id = Column(Integer, ForeignKey("empresa.id", ondelete="CASCADE"))
    nombre = Column(String(150), nullable=False)
    direccion = Column(Text)
    es_anexo = Column(Boolean, default=False)
    codigo_anexo = Column(String(10))
    serie_base = Column(Integer)
    activo = Column(Boolean, default=True)
    creado_en = Column(DateTime, server_default=func.now())

    empresa = relationship("Empresa", back_populates="locales")
    vendedores = relationship("VendedorLocal", back_populates="local", cascade="all, delete-orphan")


class VendedorLocal(Base):
    __tablename__ = "vendedor_local"
    id = Column(Integer, primary_key=True)
    persona_id = Column(Integer, ForeignKey("persona.id"))
    local_id = Column(Integer, ForeignKey("local.id", ondelete="CASCADE"))
    serie_b = Column(String(10), nullable=False)
    serie_f = Column(String(10), nullable=False)
    serie_p = Column(String(10))
    activo = Column(Boolean, default=True)
    creado_en = Column(DateTime, server_default=func.now())

    persona = relationship("Persona")
    local = relationship("Local", back_populates="vendedores")


class MetodoPago(Base):
    __tablename__ = "metodo_pago"
    id = Column(Integer, primary_key=True)
    empresa_id = Column(Integer, ForeignKey("empresa.id", ondelete="CASCADE"))
    tipo = Column(String(20), nullable=False)
    celular = Column(String(20))
    titular = Column(String(200))
    qr_url = Column(Text)
    voucher_obligatorio = Column(Boolean, default=False)
    activo = Column(Boolean, default=True)
    orden = Column(Integer, default=0)

    empresa = relationship("Empresa", back_populates="metodos_pago")


class CuentaBancaria(Base):
    __tablename__ = "cuenta_bancaria"
    id = Column(Integer, primary_key=True)
    empresa_id = Column(Integer, ForeignKey("empresa.id", ondelete="CASCADE"))
    banco = Column(String(50), nullable=False)
    tipo_cuenta = Column(String(50))
    numero = Column(String(50), nullable=False)
    cci = Column(String(50))
    titular = Column(String(200))
    activa = Column(Boolean, default=True)
    orden = Column(Integer, default=0)
    creada_en = Column(DateTime, server_default=func.now())

    empresa = relationship("Empresa", back_populates="cuentas_bancarias")


class ConfigImpresion(Base):
    __tablename__ = "config_impresion"
    empresa_id = Column(Integer, ForeignKey("empresa.id", ondelete="CASCADE"), primary_key=True)
    formato_default = Column(String(10), default="58mm")
    comprobante_default = Column(String(20), default="boleta")
    imprime_boleta = Column(Boolean, default=True)
    imprime_factura = Column(Boolean, default=True)
    imprime_proforma = Column(Boolean, default=True)
    imprime_nota_credito = Column(Boolean, default=False)
    imprime_nota_debito = Column(Boolean, default=False)
    imprime_guia_remision = Column(Boolean, default=False)
    imprime_ticket_simple = Column(Boolean, default=False)

    empresa = relationship("Empresa", back_populates="config_impresion")


class SesionAdmin(Base):
    __tablename__ = "sesion_admin"
    token = Column(String(64), primary_key=True)
    persona_id = Column(Integer, ForeignKey("persona.id", ondelete="CASCADE"))
    empresa_id = Column(Integer, ForeignKey("empresa.id"))
    creada_en = Column(DateTime, server_default=func.now())
    expira_en = Column(DateTime, nullable=False)
    ip = Column(String(50))
    user_agent = Column(Text)


class Migracion(Base):
    __tablename__ = "migracion"
    id = Column(Integer, primary_key=True)
    version = Column(String(20), unique=True, nullable=False)
    aplicada_en = Column(DateTime, server_default=func.now())


# =============================================================
# WEB PUSH NOTIFICATIONS (receptores multi-usuario)
# =============================================================
from datetime import datetime


class CodigoInvitacion(Base):
    __tablename__ = "codigos_invitacion"

    id = Column(Integer, primary_key=True)
    empresa_id = Column(Integer, ForeignKey("empresa.id", ondelete="CASCADE"), nullable=False)
    codigo = Column(String(20), unique=True, nullable=False)
    descripcion = Column(String(100))
    creado_por = Column(String(100))
    creado_en = Column(DateTime, nullable=False, default=datetime.utcnow)
    expira_en = Column(DateTime, nullable=False)
    max_usos = Column(Integer, nullable=False, default=50)
    usos_actuales = Column(Integer, nullable=False, default=0)
    activo = Column(Boolean, nullable=False, default=True)

    empresa = relationship("Empresa", lazy="joined")


class PushSuscripcion(Base):
    __tablename__ = "push_suscripciones"

    id = Column(Integer, primary_key=True)
    empresa_id = Column(Integer, ForeignKey("empresa.id", ondelete="CASCADE"), nullable=False)
    codigo_invitacion_id = Column(
        Integer,
        ForeignKey("codigos_invitacion.id", ondelete="SET NULL"),
    )
    nombre_receptor = Column(String(100))
    rol = Column(String(50), default="general")
    endpoint = Column(Text, unique=True, nullable=False)
    p256dh_key = Column(Text, nullable=False)
    auth_key = Column(Text, nullable=False)
    user_agent = Column(String(255))
    creado_en = Column(DateTime, nullable=False, default=datetime.utcnow)
    ultimo_envio_en = Column(DateTime)
    envios_exitosos = Column(Integer, nullable=False, default=0)
    envios_fallidos = Column(Integer, nullable=False, default=0)
    activo = Column(Boolean, nullable=False, default=True)

    empresa = relationship("Empresa", lazy="joined")
