"""Segunda barrera de anonimato antes de guardar una pregunta (zWeb-22).

La app ya reemplaza los nombres por [NOMBRE]. Aquí se revisa palabra por palabra
y, ante la duda, también se reemplaza: solo se conserva lo que está en el
vocabulario conocido o se parece a una palabra de pagos («mellapearon»). Una
jerga nueva quedará como [NOMBRE]; si se repite, se agrega a COMUNES o al
vocabulario del país.

Los números largos (celular, documento, cuenta, operación) pasan a [NUMERO].
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from app.services import vocabulario

NOMBRE = "[NOMBRE]"
NUMERO = "[NUMERO]"
MAX_DIGITOS = 5        # 12345 soles sí; 6 dígitos o más ya puede ser un código
PARECIDO_MINIMO = 0.72
MAX_LARGO = 400

_FICHA = re.compile(r"\[\s*(?:NOMBRE|NUMERO)\s*\]|\d(?:[\d .,:/-]*\d)?|[^\W\d_]+", re.IGNORECASE)
_LETRAS = re.compile(r"[^\W\d_]+")


def normal(palabra: str) -> str:
    sin_tildes = unicodedata.normalize("NFD", palabra.lower())
    return "".join(c for c in sin_tildes if not unicodedata.combining(c))


# Palabras corrientes en estas preguntas, sin tildes. No agregar nombres propios.
COMUNES = set("""
a al algo alguien algun alguna algunas alguno algunos ahi ahora ahorita alla alli am anoche ante anteayer antes antier
anterior anteriores aparte aqui asi aun aunque ayer bajo bastante bien buenas bueno buenos cada casi chau como con contra
cosa cosas cual cuales cualquier cuando cuanta cuantas cuanto cuantos de del demas dentro desde despues dia dias donde dos
durante e el ella ellas ellos en entonces entre era es esa esas ese eso esos esta estaba estan estar estas este esto estos
estoy exacto excepto favor fue fueron gracias ha haber habia habra han hasta hay he hice hicieron hizo hola hora horas hoy
igual incluso junto juntos la las le les lo los luego mal mas me media medio mejor menos mes meses mi mia mias mientras
minuto minutos mio mios mis mismo misma momento mucha muchas mucho muchos muy nada nadie ni ningun ninguna ninguno no nos
nosotros nuestro nuestra nunca o ok oe oye otra otras otro otros para pero pm poca poco pocos por porque primer primera
primero pronto pues que quien quienes rato recien reciente recientes se sea segun ser si sido siempre sin sino sobre sola
solo somos son su sus tal tambien tampoco tan tanto te tengo ti tiene tienen tiempo toda todas todavia todo todos tu tus
u ultima ultimas ultimo ultimos un una unas uno unos usted ustedes va van vez veces vi voy y ya yo
hermano hermana hermanos esposo esposa marido mujer hijo hija hijos hijas mama papa madre padre padres tio tia primo prima
sobrino sobrina abuelo abuela suegro suegra cunado cunada familia familiares pareja novio novia amigo amiga amigos vecino
vecina vecinos chico chica chicos chicas muchacho muchacha senor senora senorita joven jefe jefa socio socia don dona
cliente clienta clientes persona personas gente empleado empleada empleados trabajador trabajadores ayudante proveedor
proveedores pasajero pasajeros paciente pacientes alumno alumnos inquilino inquilinos casero casera
manana mananita mediodia medianoche tarde tardecita noche madrugada almuerzo desayuno cena lonche turno jornada semana
semanas semanal quincena quincenal mensual diario diaria fin finde ano anos feriado fecha fechas
lunes martes miercoles jueves viernes sabado sabados domingo domingos
enero febrero marzo abril mayo junio agosto septiembre setiembre octubre noviembre diciembre
cero tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince dieciseis diecisiete dieciocho diecinueve
veinte veintiuno veintidos veinticinco treinta cuarenta cincuenta sesenta setenta ochenta noventa cien ciento doscientos
trescientos cuatrocientos quinientos seiscientos setecientos ochocientos novecientos mil cuarto mitad par centavo
centavos centimo centimos
abono abonaron aca acaba acaban acumulado adelanto aparece aparecio app banco bancos banca bancario billetera
billeteras boleta boletas busca buscame buscar caja cae caen caer caido cancelaron cancelo cantidad carrera carreras
cayeron cayendo cayo celular cerrar cerre cierre cobrado cobrar cobre cobro cobros codigo compra compras compro compraron
comparado confirma confirmame confirmar confirmaron consulta cuenta cuentame cuentas da dame dar debe deben debia debian
deposita depositado depositan depositar deposite deposito depositos depositaron deuda devolucion devolvieron diga dime
dinero dieron dio digital dijeron dijo empece empezo empezar encuentra entra entraron entrado entrar entro entradas envia
enviado enviar enviaron envio envios esperaba esperando falta faltan faltaba ganado ganamos ganancia ganancias ganar gane
genere gasto gastos gaste ganaron grande grandes hacer hago haciendo haz ingresado ingresaron ingreso ingresos junte
juntado juntamos juntar llamado llamo llamaron llama llego llegaron llegado llegar llegue llega llevamos lleva llevo
local lista listado listame listar mandado mandan mandar mandaron mando mande mayor mayores menor menores maximo minimo
monto montos mostrar muestra muestrame movimiento movimientos movil negocio negocios necesito numero operacion operaciones
paga pagado pagan pagar pagaron pague pagina pasada pasado pasadas pasados pasaron paso pedido pedidos pendiente pendientes
pequeno plata precio producto promedio puesto pude puede puedes puedo quedo queda quedan quiero real realizado recaudado
recaude recaudo recibi recibido recibidos recibimos recibio recibir recibo recibos registrado registro repite reporte resumen
resta saber sabes saldo salida salio sale saque suma sumame suman sumado tarjeta tarjetas telefono tienda total totales
trabajando trabajado trabajar trabaje transaccion transacciones transferencia transferencias transferido transferir
transfirio transfirieron trajo trajeron venda vende vendi vendido vendimos vender venta ventas ver verifica
verificar veo vino vinieron viaje viajes yapeado yapeados yapeame yapean yapear yapearon yapeo yapeaste plineado plinearon
plineo plinear pagook pregunta nuevo nueva nuevos abri abrimos abrio abierto abrir
interbank bbva bcp scotiabank tunki pichincha banbif nacion efectivo izipay niubiz pos qr
""".split())

# Nombres y apellidos que además son palabras corrientes: ante la duda, se
# reemplazan. Los demás nombres no hacen falta aquí (lo desconocido se reemplaza).
NOMBRES = set("""
rosa rosas luz cruz flor flores paz mercedes pilar dolores consuelo esperanza gloria victoria socorro amparo milagros
angel angeles jesus leon salvador julio julia augusto santos ramos reyes rojas leal bravo blanca blanco clara
rio rios torres castillo iglesias campos prado vega luna estrella perla marina rocio alba aurora celeste violeta
modesto justo franco segundo segunda tercero ventura prospero
""".split())

_PERMITIDAS = (COMUNES | {normal(p) for t in vocabulario.textos() for p in _LETRAS.findall(t)}) - NOMBRES
_DE_PAGOS = ("yapearon", "yapeo", "yapeado", "plinearon", "plineado", "depositaron", "depositado", "transfirieron",
             "transferencia", "billetera", "mandaron", "enviaron", "cancelaron", "recaudado")
# «en julio», «mes de julio», «15 de julio»: el mes, no la persona.
_MES_JULIO = re.compile(r"(?:\ben|\bmes de|\d de|\bdesde|\bhasta) $")
_NO_SON_NOMBRE = {"mi", "mis", "el", "la", "los", "las", "de", "del", "don", "dona", "senor", "senora"}


def _se_conserva(palabra: str, antes: str) -> bool:
    if palabra == "julio":
        return bool(_MES_JULIO.search(antes))
    if palabra in NOMBRES:
        return False
    if palabra in _PERMITIDAS:
        return True
    return len(palabra) >= 6 and any(
        SequenceMatcher(None, palabra, p).ratio() >= PARECIDO_MINIMO for p in _DE_PAGOS)


def anonimizar(texto: str, persona: str | None = None) -> str:
    """Minúsculas, sin signos, con [NOMBRE] y [NUMERO]. `persona`: el nombre que
    la IA reconoció en la pregunta; se reemplaza aunque parezca una palabra común."""
    de_persona = {normal(p) for p in _LETRAS.findall(persona or "")} - _NO_SON_NOMBRE
    salida: list[str] = []
    for ficha in _FICHA.findall(texto):
        if ficha.startswith("["):
            nueva = NUMERO if "numero" in ficha.lower() else NOMBRE
        elif ficha[0].isdigit():
            nueva = NUMERO if sum(c.isdigit() for c in ficha) > MAX_DIGITOS else " ".join(ficha.split())
        else:
            n = normal(ficha)
            conserva = n not in de_persona and _se_conserva(n, normal(" ".join(salida)) + " ")
            nueva = ficha.lower() if conserva else NOMBRE
        if not (nueva == NOMBRE and salida and salida[-1] == NOMBRE):   # nombre y apellido: uno solo
            salida.append(nueva)
    return " ".join(salida)[:MAX_LARGO]
