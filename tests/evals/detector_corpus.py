"""Corpus para medir detectores de entidades (11.2): textos tipo BCV con datos sembrados.

Cada caso: (texto, lo que debe ocultarse, lo que debe quedar visible). Los nombres son
inventados y ninguno está en config/privacy.yaml: se mide al detector, no a las listas.
"""

CASES: list[tuple[str, list[str], list[str]]] = [
    (
        "Buenos días, le escribe Mariela Contreras de la Gerencia de Operaciones Cambiarias. "
        "Adjunto el informe solicitado por el Lic. Rafael Urdaneta Peña.",
        ["Mariela Contreras", "Rafael Urdaneta Peña", "Gerencia de Operaciones Cambiarias"],
        ["informe"],
    ),
    (
        "Reunión con Huawei y Telefónica para revisar el enlace de contingencia del jueves.",
        ["Huawei", "Telefónica"],
        ["Reunión", "enlace de contingencia", "jueves"],
    ),
    (
        "El proyecto Centinela pasa a fase de pruebas; responsable: Gustavo Lira.",
        ["Centinela", "Gustavo Lira"],
        ["fase de pruebas", "responsable"],
    ),
    (
        "Por favor confirma con Yelitza si el proveedor Sistemas Andinos C.A. firmó el contrato.",
        ["Yelitza", "Sistemas Andinos"],
        ["proveedor", "contrato"],
    ),
    (
        "Asunto: Migración del core bancario\nDe: Óscar Villalba\nPara: equipo de arquitectura\n"
        "Necesitamos la aprobación antes del cierre de mes.",
        ["Óscar Villalba"],
        ["Migración del core bancario", "equipo de arquitectura", "cierre de mes"],
    ),
    (
        '{"items": [{"name": "Actualizar firewall perimetral", "Responsable": "Nathaly Briceño", '
        '"Estado": "En curso"}, {"name": "Auditoría ISO 27001", "Responsable": "Jesús Marcano", '
        '"Estado": "Completada"}]}',
        ["Nathaly Briceño", "Jesús Marcano"],
        ["Actualizar firewall perimetral", "En curso", "Completada", "ISO 27001"],
    ),
    (
        "La Superintendencia de las Instituciones del Sector Bancario pidió el reporte trimestral.",
        ["Superintendencia de las Instituciones del Sector Bancario"],
        ["reporte trimestral"],
    ),
    (
        "Llamar a Rosa Elena Quintero por el tema del presupuesto de dos millones de bolívares.",
        ["Rosa Elena Quintero", "dos millones de bolívares"],
        ["presupuesto"],
    ),
    (
        "Evento: Comité de Riesgo Tecnológico. Invitados: Ernesto Salas, Patricia Mora, "
        "Wilmer Torrealba. Sala: Piso 8.",
        ["Ernesto Salas", "Patricia Mora", "Wilmer Torrealba"],
        ["Comité de Riesgo Tecnológico", "Piso 8"],
    ),
    (
        "Mañana viene el equipo de Microsoft a presentar Azure Arc; coordina con Kelly.",
        ["Microsoft", "Kelly"],
        ["Mañana", "equipo"],
    ),
    (
        "Hola, soy Josefina. ¿Puedes revisar la tarea Plan de capacitación en Monday?",
        ["Josefina"],
        ["Plan de capacitación", "Monday"],
    ),
    (
        "Según Andrés Bello Rondón, la plataforma Orinoco Pagos tendrá ventana el sábado.",
        ["Andrés Bello Rondón", "Orinoco Pagos"],
        ["plataforma", "ventana", "sábado"],
    ),
    (
        "El Ministerio del Poder Popular de Economía solicitó una reunión con el Vicepresidente.",
        ["Ministerio del Poder Popular de Economía"],
        ["reunión", "Vicepresidente"],
    ),
    (
        "Pendiente: renovación de licencias con Kaspersky y soporte de Cisco hasta diciembre.",
        ["Kaspersky", "Cisco"],
        ["renovación de licencias", "diciembre"],
    ),
    (
        "Saludos cordiales,\nIng. Fernando Arismendi\nCoordinador de Redes",
        ["Fernando Arismendi"],
        ["Coordinador de Redes"],
    ),
    (
        "Se reasignó la tarea a Daniela; Ramírez sigue de vacaciones hasta el lunes.",
        ["Daniela", "Ramírez"],
        ["tarea", "vacaciones", "lunes"],
    ),
    (
        "El sistema SIGECOF presenta lentitud desde la actualización de anoche.",
        ["SIGECOF"],
        ["lentitud", "actualización"],
    ),
    (
        "Coordinar con PDVSA y Banco de Venezuela la prueba de conciliación interbancaria.",
        ["PDVSA", "Banco de Venezuela"],
        ["prueba de conciliación interbancaria"],
    ),
    (
        "La consultora Deloitte entregó el diagnóstico; Mónica Herrera lo revisará.",
        ["Deloitte", "Mónica Herrera"],
        ["consultora", "diagnóstico"],
    ),
    (
        "Fase: Ejecución. Prioridad: Alta. Avance: 60 %. Responsable: Carlos Eduardo Pinto.",
        ["Carlos Eduardo Pinto"],
        ["Fase", "Ejecución", "Prioridad", "Alta", "Avance"],
    ),
    (
        "Te reenvío lo que mandó Alejandra Sosa sobre el incidente en el portal Patria Digital.",
        ["Alejandra Sosa", "Patria Digital"],
        ["incidente", "portal"],
    ),
    (
        "Agenda: 9:00 Desayuno con Leonardo Vivas (Mercantil). 11:00 Revisión de Kanban.",
        ["Leonardo Vivas", "Mercantil"],
        ["Desayuno", "Revisión de Kanban"],
    ),
    (
        "El contrato con la empresa Tecnologías del Caribe vence el 31 de marzo.",
        ["Tecnologías del Caribe"],
        ["contrato", "31 de marzo"],
    ),
    (
        "¿Qué tareas tiene pendientes Gabriela en el tablero de Asignaciones?",
        ["Gabriela"],
        ["tareas", "pendientes", "Asignaciones"],
    ),
    (
        "Nota de Héctor: el aplicativo Guardián Fiscal no pasó la prueba de penetración.",
        ["Héctor", "Guardián Fiscal"],
        ["aplicativo", "prueba de penetración"],
    ),
    (
        "Invitación: Revisión trimestral con la Contraloría General de la República.",
        ["Contraloría General de la República"],
        ["Revisión trimestral"],
    ),
    (
        "Yohana Medina y Luisana Carrasco quedan a cargo del despliegue de Kubernetes.",
        ["Yohana Medina", "Luisana Carrasco"],
        ["despliegue", "Kubernetes"],
    ),
    (
        "El fondo aprobado fue de quinientos mil dólares para el sitio alterno.",
        ["quinientos mil dólares"],
        ["fondo aprobado", "sitio alterno"],
    ),
    (
        "Escalar a Moisés Guevara si SWIFT reporta rechazos en la ventana de las 14:00.",
        ["Moisés Guevara"],
        ["Escalar", "rechazos", "ventana"],
    ),
    (
        "Por favor, revisa los correos sin leer y dime cuáles son urgentes.",
        [],
        ["revisa", "correos sin leer", "urgentes"],
    ),
    (
        "La firma Ernst & Young auditará el módulo de nómina junto a Milagros Peña.",
        ["Ernst & Young", "Milagros Peña"],
        ["auditará", "módulo de nómina"],
    ),
    (
        "Leonel coordinó con Fortinet y VMware la renovación del centro de datos.",
        ["Leonel", "Fortinet", "VMware"],
        ["renovación del centro de datos"],
    ),
    (
        "El sistema Tesorero 2.0 falló; Iris Mendoza abrió el caso con IBM.",
        ["Tesorero 2.0", "Iris Mendoza", "IBM"],
        ["falló", "abrió el caso"],
    ),
    (
        "Asunto: Viáticos\nDe: Bárbara Ochoa\nAutorizo un millón doscientos mil bolívares.",
        ["Bárbara Ochoa", "un millón doscientos mil bolívares"],
        ["Viáticos", "Autorizo"],
    ),
    (
        "¿Ya firmó Ricardo el acta con la Universidad Central de Venezuela?",
        ["Ricardo", "Universidad Central de Venezuela"],
        ["firmó", "acta"],
    ),
    (
        "Reunión del Consejo Nacional Electoral con la Gerencia de Tesorería y Zulay.",
        ["Consejo Nacional Electoral", "Gerencia de Tesorería", "Zulay"],
        ["Reunión"],
    ),
    (
        "Se migró Sigefirrhh a la nube de Oracle Cloud; responsable: Ángel Barrios.",
        ["Sigefirrhh", "Ángel Barrios"],
        ["migró", "nube", "responsable"],
    ),
    (
        "Recordatorio: el comité revisará los indicadores del trimestre el martes.",
        [],
        ["Recordatorio", "comité", "indicadores del trimestre", "martes"],
    ),
]
