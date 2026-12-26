# adaptive-dpi para Android — Guía de uso

[Русский](USER_GUIDE_RU.md) · [English](USER_GUIDE_EN.md) · Español · [Deutsch](USER_GUIDE_DE.md)

La interfaz de la compilación de `main` está en ruso. Las etiquetas en español corresponden al candidato local 2.4g. Las diferencias que afectan a los pasos se indican en cada sección.

## 1. Para qué sirve la aplicación

adaptive-dpi trabaja con las conexiones de red en el teléfono mediante la función VPN de Android. Funciona sin acceso root y sin un servidor VPN externo obligatorio. Puede iniciar una sesión de prueba, usar modos experimentales de transporte y consultar el diagnóstico.

**Una VPN activa indica el estado de la sesión.** Para saber si un sitio o servicio funciona, compruebe que aparece el contenido que esperaba, aunque ya haya observado tráfico en ambos sentidos. La aplicación no garantiza un cambio de la IP pública ni el acceso a contenido sujeto a restricciones regionales.

### Dónde encontrar cada función

En la compilación de `main`, el menú de navegación aparece abajo. En el candidato local 2.4g, puede aparecer en un lateral según el tamaño de la ventana.

| Sección | Qué puede hacer |
|---|---|
| **Inicio** | Consultar el estado de la VPN, iniciar una sesión de prueba o detenerla. |
| **Diagnóstico** | Consultar eventos, errores y métricas de transferencia, y preparar informes. |
| **Ajustes** | Cambiar la apariencia, abrir los ajustes de notificaciones de Android y consultar los modos experimentales y los datos de la aplicación. |

### Qué hay en Ajustes

En la compilación de `main`, el tema y los controles de notificaciones están en **Ajustes** («Настройки»). Para abrir esta guía desde la aplicación, vaya a **Acerca de la aplicación → Proyecto en GitHub** («О приложении → Проект на GitHub») y busque la [sección de documentación del README](../README.md#документация).

**Candidato local 2.4g.** Pulse **Ajustes** en el menú de navegación.

- **Apariencia** agrupa el tema, la paleta y el fondo negro para el tema oscuro.
- **Idioma** permite elegir **Español** o **Como en el teléfono**. En el segundo caso, el candidato sigue el orden de idiomas del teléfono y usa el ruso si ninguno coincide.
- **Notificaciones** describe las notificaciones del servicio y los errores. **Configurar las notificaciones** abre los ajustes de Android para adaptive-dpi, si están disponibles.
- **Para desarrolladores** contiene los modos experimentales. Consulte la sección 4 para saber qué conexiones abarca cada modo.
- **Acerca de la aplicación** muestra la versión y los datos de compilación e incluye **Proyecto en GitHub** y los enlaces de **Licencias**. Si la aplicación no puede abrir uno, muestra «No se pudo abrir el enlace».

Use **Volver a Ajustes** desde una sección, **Volver a Inicio** desde el menú o la acción Atrás de Android.

### Cambiar la apariencia

En **Tema** elija **Del sistema**, **Claro** u **Oscuro**. **Del sistema** sigue el tema claro u oscuro de Android.

En el candidato, abra **Ajustes → Apariencia** para elegir también estas opciones:

- En **Paleta**, elija **Clásica**, **Océano**, **Lavanda**, **Grafito** o **Ámbar**.
- **Fondo negro AMOLED con el tema oscuro** pone el fondo en negro cuando se aplica el tema oscuro. También funciona con **Del sistema** si Android usa su tema oscuro.

En esa pantalla, la aplicación muestra la nueva selección mientras la guarda automáticamente. Durante la escritura puede ver «Guardando la apariencia…». Si se guarda correctamente y los ajustes pueden leerse al volver a abrir la aplicación, se aplicará la selección guardada.

Si el guardado falla, la pantalla muestra un aviso y vuelve a la última selección confirmada. El estado de lo escrito en el dispositivo puede seguir siendo incierto. Si falla la lectura, se usa el tema del sistema con la paleta clásica. Pulse **Volver a intentar la lectura**. Los controles de apariencia vuelven a estar disponibles cuando se cargan los ajustes.

## 2. Permisos y decisiones

### Permiso para la VPN

Al iniciar la VPN, Android puede pedirle autorización para crear una conexión VPN. Si acepta la solicitud del sistema, la aplicación comprueba si dispone del permiso e intenta iniciar la sesión.

Si rechaza o cierra la solicitud, no se establece la conexión. «No se ha concedido el permiso para la VPN» puede indicar también que canceló la solicitud. Android puede omitir la pregunta si el permiso sigue disponible. Detener la VPN por la vía habitual no revoca por sí solo el permiso.

### Si ya hay otra VPN activa

Al intentar iniciar una sesión, puede aparecer «Se detectó otra VPN». Es posible que la aplicación no pueda identificar a quién pertenece.

| Acción | Qué ocurre |
|---|---|
| **Cambiar de VPN** | Autoriza un intento de cambio de conexión. Android puede pedir el permiso por separado. |
| **Ajustes de VPN** | Abre los ajustes de conexiones VPN de Android. |
| **Cancelar** | Cancela el intento de cambio. Use esta opción si necesita conservar su conexión actual. |

Aunque no aparezca el aviso, el inicio puede fallar.

### Si está restringida la configuración de VPN

«Configuración de VPN restringida» indica que Android limita los cambios de VPN en el perfil actual. Abra **Ajustes de VPN**. Si una organización administra el dispositivo, puede que necesite consultar a su administrador.

Si Android no muestra la solicitud esperada, revise **VPN siempre activada** y **Bloquear conexiones sin VPN** en los ajustes del sistema. Tenga en cuenta las políticas de su dispositivo antes de cambiarlas.

### Permiso para las notificaciones

En Android 13 o posterior puede aparecer otra solicitud al iniciar la VPN. Puede denegarla y seguir iniciando la VPN, aunque algunas notificaciones pueden no aparecer en el panel de Android.

En el candidato, abra **Ajustes → Notificaciones → Configurar las notificaciones**. En `main`, el botón está en **Ajustes**. Android puede volver a mostrar la solicitud según el permiso actual y los ajustes guardados. Esto incluye el caso en que la aplicación no pudo guardar la información sobre una solicitud anterior.

### Qué decide usted

Usted decide si inicia la VPN, cambia desde otra conexión VPN, usa modos experimentales, guarda un informe o lo comparte. El permiso para la VPN y la decisión de compartir un informe son independientes. Puede consultar los registros sin compartirlos.

## 3. Iniciar y detener la VPN

### Iniciar una sesión

1. Abra **Inicio**.
2. Pulse **Iniciar una sesión de prueba**.
3. Si Android solicita permiso, decida si autoriza la conexión.
4. Compruebe el estado en **Inicio**. «Sesión de prueba iniciada» confirma que se creó la conexión VPN de prueba.

En esta sesión, las demás aplicaciones siguen usando su conexión habitual.

### Mensajes en Inicio

| Mensaje en el candidato 2.4g | Qué significa |
|---|---|
| VPN desactivada | Ahora no hay una sesión activa de adaptive-dpi. Consulte en **Diagnóstico** cómo terminó la sesión anterior y qué se sabe de la liberación de recursos y la transferencia de datos. |
| Esperando permiso | La aplicación espera el resultado de la comprobación del permiso de Android. |
| Iniciando el servicio de VPN | Se solicitó el inicio. La disponibilidad del servicio sigue pendiente de confirmación. |
| Sesión de prueba iniciada | Se creó la conexión VPN de prueba. |
| TUN creado. Inicializando el motor | Se creó la conexión de red virtual. La aplicación está preparando el transporte. |
| Motor de red en ejecución | El motor de red está en ejecución. La transferencia efectiva se comprueba aparte. |
| Deteniendo el servicio | La aplicación está cerrando la sesión. |
| No se ha concedido el permiso para la VPN | La solicitud terminó sin autorización. Puede haberse cancelado. |
| El permiso para la VPN ya no está disponible | La aplicación ya no puede usar el permiso anterior. La causa puede ser desconocida. |
| No se pudo iniciar la VPN | Se produjo un error durante alguna fase del inicio. |
| Error de VPN | Falló una operación de VPN. Compruebe si se confirmó el fin de la sesión anterior. |

Puede producirse un error antes de que empiece la transferencia. Consulte el diagnóstico para conocer el alcance de lo observado.

### Detener la VPN

Pulse **Detener la VPN** en **Inicio** o **Detener** en la notificación del servicio, si está disponible. Espere a que termine el proceso. Pulsar varias veces no lo acelera.

Tras una detención normal, **Inicio** muestra «VPN desactivada». Si aparece un error, busque avisos sobre cómo terminó la sesión. Si pide detenerla durante el inicio, las operaciones ya iniciadas pueden tardar en finalizar.

### Si la detención se demora

El aviso indica que una fase está tardando más de lo esperado. La detención sigue en curso y puede completarse por sí sola.

También puede haber una demora tras un error de inicio sin que haya aparecido «Deteniendo el servicio». Si persiste, siga las indicaciones de **Desconectar la VPN desde Android** en **Inicio** o **Diagnóstico**.

### Si no se confirma el fin de la sesión anterior

Si aparece «No se ha confirmado la liberación de los recursos de la sesión anterior», el inicio de otra sesión queda bloqueado.

1. Abra **Diagnóstico** y revise cómo terminó la sesión.
2. Si el aviso persiste, pulse **Abrir los ajustes de VPN**.
3. Busque adaptive-dpi-android en los ajustes de VPN de Android y desconéctela si sigue activa.
4. Si esto no basta, fuerce la detención de adaptive-dpi desde los ajustes de Android y vuelva a abrirla.
5. Compruebe el estado actual antes de volver a intentar iniciar la sesión.

Si la aplicación no puede abrir los ajustes de VPN, búsquelos en la aplicación **Ajustes** de Android. Si el sistema bloquea las conexiones sin VPN, el acceso a Internet puede seguir interrumpido después de detenerla.

## 4. Qué aplicaciones usan la VPN

| Modo | Conexiones que abarca |
|---|---|
| Sesión de prueba | Ocupa la conexión VPN del sistema. El tráfico de otras aplicaciones sigue su ruta habitual. |
| Transporte local experimental | Solo las conexiones de adaptive-dpi hacia una dirección IPv4 privada. |
| Tráfico de la aplicación · modo experimental | Las conexiones IPv4 de la aplicación seleccionada, incluidas TCP, UDP y DNS. |

En **Ajustes → Para desarrolladores** están los modos experimentales. IPv6 se bloquea para la aplicación incluida mientras dura el modo experimental.

- Para el **Transporte local experimental**, indique la **Dirección IPv4 privada del servidor de pruebas** y pulse **Iniciar el transporte experimental**.
- Para **Tráfico de la aplicación · modo experimental**, introduzca el **Nombre del paquete de la aplicación instalada** y pulse **Iniciar el transporte de la aplicación**. El nombre del paquete identifica la aplicación en Android y puede diferir del nombre que aparece bajo su icono.

La aplicación seleccionada debe estar instalada en el perfil actual y hace falta una red adecuada. Incluso con un nombre de paquete válido, el inicio puede fallar. Si la red de base se pierde o cambia, la sesión experimental puede detenerse.

El alcance se limita a los modos de la tabla. El encabezado «Elusión inteligente» por sí solo no confirma que se apliquen ajustes automáticos de red. El modo experimental de una aplicación no aplica medidas de elusión de DPI.

### Cómo saber si se transfieren datos

Abra **Diagnóstico** y consulte **Motor de red**.

| Indicación | Qué puede confirmar |
|---|---|
| El motor de red aún no está conectado | No hay datos de transporte. Esto es lo esperado en una sesión de prueba. |
| Motor en ejecución. Esperando tráfico en ambos sentidos | El motor está disponible. Falta observar tráfico en ambos sentidos. |
| Se registró tráfico en ambos sentidos a través de TUN | Se observó el envío y la recepción de datos durante la sesión. |
| Las mediciones disponibles ya no confirman actividad | Con los datos actuales no se puede confirmar que siga habiendo actividad. |
| No se ha confirmado la detención del transporte | Todavía falta información para confirmar que el transporte se detuvo. |

Si se avisa de una demora al actualizar las métricas, espere a que cambie el estado. Una demora por sí sola no demuestra que el motor haya dejado de responder.

**Compruebe el resultado en la aplicación que le interesa.** Por ejemplo, abra la página y compruebe que muestra el contenido esperado. Una conexión segura establecida confirma que se pudo conectar. La recepción del contenido se verifica por separado. Los contadores no identifican por sí solos la causa de un problema de acceso.

## 5. Notificaciones, reapertura e interrupciones

### Notificaciones que puede recibir

- La notificación del **Servicio de VPN** permite abrir la aplicación y, si aparece la acción **Detener**, solicitar el fin de la sesión.
- «El sistema desconectó la VPN» puede ofrecer **Volver a activar**.
- Una notificación de error crítico puede ofrecer **Ver detalles** del evento.

La aparición de avisos depende del permiso de Android, de los ajustes y de las categorías de notificaciones. La notificación de la sesión experimental puede usar una descripción genérica. Consulte la aplicación para saber qué conexiones cubre la sesión. Puede haber errores sin un aviso visible y la aplicación puede limitar temporalmente las notificaciones si se repite el mismo error.

### Si Android retira el permiso de VPN

La aplicación inicia la detención. La causa exacta de la retirada puede ser desconocida.

En la compilación de `main`, la notificación puede aparecer mientras la sesión anterior sigue cerrándose. Al pulsar la notificación o su botón de reactivación, usted solicita otro intento de conexión. Si la sesión anterior sigue deteniéndose, el intento puede no continuar. Espere a que termine y, si necesita conectarse, inicie una sesión de prueba desde **Inicio**. La activación es manual y el intento puede usar un modo distinto del modo experimental anterior.

En el candidato local integrado, la notificación solo puede aparecer cuando la VPN se ha detenido por completo. Al pulsar la notificación se abre la aplicación para consultar el estado. Para solicitar una nueva sesión, pulse **Volver a activar** si la acción está disponible o inicie una sesión de prueba desde **Inicio**. Android puede volver a solicitar el permiso.

### Qué ocurre al volver a abrir la aplicación

Si la aplicación siguió en ejecución, puede encontrar la misma sesión. Abrirla por sí solo no inicia otra conexión. La pantalla restaurada tampoco confirma que continúe la sesión anterior.

Tras reiniciar el teléfono o si Android detuvo la aplicación, compruebe **Inicio**. Si la VPN está desactivada y la necesita, iníciela manualmente. La función de VPN siempre activada de adaptive-dpi está deshabilitada en las revisiones descritas.

### Si aparece un aviso de sesión interrumpida

Al volver a abrir la aplicación puede detectarse que una sesión anterior quedó sin cerrar, por ejemplo tras una detención forzada. La tarjeta de **Inicio** puede decir «La VPN se detuvo debido a un fallo» aunque la causa sea desconocida. El momento registrado puede corresponder a la detección y la hora real de la interrupción puede ser desconocida.

En el candidato local 2.4g, el título de la notificación correspondiente es «La sesión anterior de VPN se interrumpió.» Una entrada sobre un error de la aplicación o sobre la finalización de su proceso por Android no confirma que hubiera una VPN activa.

Cuando hay varios avisos, la aplicación muestra uno en **Inicio** según su prioridad. Si ofrece **Activar**, ese botón solicita una nueva sesión de prueba. Compruebe en **Inicio** si aparece «Sesión de prueba iniciada». Si el diálogo de un error ofrece **Volver a iniciar la VPN**, también requiere que usted solicite el inicio.

### Qué ocurre al cerrar un aviso

| Acción | Efecto |
|---|---|
| Quitar una notificación de error del panel de Android | Desaparece la notificación. La entrada sigue en el registro y queda sin marcar como revisada si aún no lo estaba. |
| Abrir una notificación de error o consultar sus detalles | Puede revisar los datos disponibles. Abrirlos por sí solo no registra la revisión. |
| Cerrar el diálogo de un error concreto | La aplicación intenta marcar ese evento como revisado. |
| Cerrar la tarjeta de fallo de **Inicio** | La aplicación intenta marcar como revisados los avisos correspondientes de la lista disponible. |

Las marcas se guardan en segundo plano. Si falla la escritura, el aviso puede reaparecer al abrir la aplicación. Si había varios eventos, solo algunas marcas pueden quedar guardadas. Cerrar un aviso conserva la entrada del registro y no resuelve el problema.

Si abre una notificación antigua, compruebe la hora y la descripción del evento mostrado. La entrada original puede haber desaparecido del historial limitado y la aplicación puede abrir otro error disponible.

## 6. Cómo leer el diagnóstico

En **Diagnóstico** hay tres registros:

- **Registro de eventos de VPN**. Muestra la secuencia de acciones y sucesos de la conexión VPN.
- **Registro de errores**. Recoge problemas registrados.
- **Registro del transporte**. Detalla operaciones individuales de transferencia.

El historial es limitado. Las entradas nuevas pueden reemplazar a las antiguas.

### Registro de eventos de VPN

Pulse un evento para abrir **Detalles técnicos**. En la compilación de `main`, los detalles aparecen en un diálogo. Puede que falten algunos datos, como el identificador de sesión o el código de diagnóstico.

| Nivel | Significado |
|---|---|
| Información | Eventos informativos, como una solicitud de inicio o el fin de una sesión. |
| Advertencia | Eventos que pueden requerir atención, como un cambio de red o una solicitud cancelada. |
| Error | Fallos de operaciones u otros errores registrados. |

### Avisos sobre datos incompletos

| Mensaje o situación | Qué puede concluir |
|---|---|
| Cargando el registro de eventos… | El registro aún se está leyendo. Espere al resultado. |
| Registro vacío sin avisos | En el historial cargado no hay entradas disponibles y no se han indicado pérdidas. |
| Datos incompletos | El recuento solo incluye las entradas que se pudieron obtener. |
| Recuento desconocido | No hay entradas disponibles para contar y no se puede confirmar que no hayan ocurrido eventos. |
| Entradas dañadas | Parte de los datos guardados no se pudo leer. |
| Eventos omitidos, ordinarios o críticos | Faltan algunos eventos en el historial disponible. |
| Error al leer o escribir el registro | Los datos mostrados pueden estar incompletos o dejar de estar disponibles al reiniciar la aplicación. |

Los recuentos de entradas ilegibles y eventos omitidos no se suman directamente al total. Se pueden desconocer los detalles de lo que falta.

En `main`, el aviso de que el registro aún está vacío puede aparecer junto con pérdidas o errores de almacenamiento. En ese caso no equivale a un cero confirmado. El candidato 2.4g muestra «El historial está incompleto. No hay eventos disponibles para mostrar» si detecta esa situación.

### Registro de errores

Seleccione una entrada y pulse **Detalles técnicos**. Los detalles pueden incluir la hora, la descripción, la fase del error, el estado de VPN y datos sobre el fin de la sesión.

Una entrada describe un hecho pasado y puede seguir visible cuando el problema ya terminó. Un aviso de historial incompleto puede aparecer mientras se recuperan datos. Si persiste, aún puede consultar las entradas disponibles. Registrar otro error correctamente no recupera los datos que faltaban.

### Métricas de transferencia

| Métrica | Qué muestra |
|---|---|
| Paquetes de TUN | Número de paquetes enviados y recibidos a través de la conexión VPN virtual. |
| Bytes por la ruta directa | Cantidad de datos enviados y recibidos en el tramo hacia la red. |
| Conexiones | Conexiones activas que contabilizó la aplicación al tomar la medida. |
| Conexiones abiertas y cerradas | Recuentos separados de aperturas y cierres. |
| Errores | Número de fallos registrados en operaciones individuales. |

Las **Métricas provisionales de la sesión** pueden cambiar. Pueden seguir siendo provisionales tras la detención si no se obtuvieron mediciones finales.

Las **Métricas finales de la sesión** corresponden a la sesión terminada. El resultado de cada conexión se comprueba aparte. Si falta un valor, considérelo desconocido.

### Resumen y registro del transporte

El **Resumen del transporte** puede corresponder a la sesión en curso o a la última guardada. Compruebe a qué sesión se refieren las cifras. Incluso si una entrada antigua indica que era la sesión actual, compruebe **Inicio** para saber si la VPN sigue activa.

Los fallos de operaciones se clasifican como esperados, inesperados o desconocidos. Su total no mide el número de sitios inaccesibles. La aplicación puede agrupar eventos repetidos u omitir detalles. El número de filas, las repeticiones y el total de fallos pueden diferir.

La primera vista muestra hasta 15 entradas disponibles. Pulse **Mostrar más** para ver otras si las hay.

El número de entradas guardadas puede diferir del número de filas. Si se indica un error de almacenamiento, una lista vacía o un tamaño en disco de cero no confirma que no haya habido eventos. En el candidato, la suma de tamaños obtenidos y el recuento del índice se presentan por separado cuando uno de los datos no está disponible. Un cero del índice solo describe el índice y una suma parcial sigue siendo parcial aunque sea cero.

Si las métricas del motor difieren del resumen, es posible que correspondan a momentos distintos.

## 7. Borrar el historial

1. Abra **Diagnóstico**.
2. Busque **Registro de eventos de VPN** y espere a que se cargue.
3. Pulse **Borrar el registro**, si está disponible.
4. Revise el alcance del borrado y confirme. Para conservar las entradas, pulse **Cancelar** o cierre el diálogo.

El botón aparece únicamente si el registro ya está cargado y se cumple al menos una de estas condiciones: hay una entrada disponible o se detecta un error de almacenamiento. Un recuento de entradas ilegibles o de eventos omitidos por sí solo no hace aparecer el botón.

Este borrado afecta a todo el registro de eventos de VPN. El borrado correcto restablece el recuento guardado de entradas ilegibles de este registro.

### Qué queda después de borrar el registro de eventos de VPN

- El registro de errores y el registro del transporte.
- Los ajustes de la aplicación.
- Los recuentos de eventos omitidos que siga manteniendo en memoria la aplicación abierta.
- Los informes ya preparados.
- Los documentos guardados, archivos adjuntos compartidos y copias que tengan los destinatarios.

Tras un borrado correcto, el aviso de eventos omitidos puede seguir visible aunque el botón desaparezca. Esto por sí solo no indica que se conserven las entradas antiguas.

Si aparece «No se pudo borrar el registro de eventos de VPN», el borrado no se ha confirmado. Vuelva a consultar el historial disponible. Cerrar la pantalla después de confirmar puede dejar el borrado todavía en curso.

En `main`, el borrado disponible se limita al registro de eventos de VPN. En el candidato 2.4g, **Ajustes → Borrar todos los registros** es una acción distinta. La confirmación abarca también el registro de errores, el del transporte y los informes preparados dentro de la aplicación. Si aparece «No se confirmó el borrado de los siguientes datos», revise los elementos enumerados. Los documentos externos y los archivos ya transferidos siguen su propio ciclo de vida. Un guardado externo ya autorizado puede quedar con resultado desconocido. No hay controles de borrado independientes para cada uno de los otros dos registros.

### Cuánto dura el historial

El registro de eventos de VPN y el registro del transporte tienen límites de almacenamiento. Sus entradas no tienen una fecha común de borrado.

El registro de errores tiene un límite de antigüedad de siete días cuando la aplicación puede determinar de forma fiable la edad de cada entrada. Tras reiniciar el teléfono esto puede no ser posible. Las entradas antiguas pueden desaparecer antes si el registro se llena, y algunos datos pueden permanecer más allá del límite indicado.

## 8. Guardar o compartir el diagnóstico

### Elegir el informe

| Qué necesita | Dónde abrirlo | Qué incluye |
|---|---|---|
| Información general sobre el funcionamiento | **Diagnóstico → Exportar el diagnóstico** | Datos de la aplicación y del dispositivo, estado de la VPN, métricas disponibles, resumen del transporte si existe, eventos de VPN y errores. |
| Detalles de un error | **Registro de errores →** seleccione una entrada **→ Detalles técnicos → Exportar el informe de error** | Información del evento seleccionado. |
| Detalles de la transferencia | **Registro del transporte → Exportar el registro del transporte** | Resumen del transporte si existe y entradas guardadas disponibles sobre el transporte. |

La tarjeta de fallo en **Inicio** puede ofrecer **Exportar el informe de un evento**. El informe corresponde al evento que se muestra en la tarjeta.

El informe general incluye el resumen del transporte cuando está disponible. Las entradas detalladas del transporte se exportan por separado.

### Qué puede revisar antes de compartir

**Exportar el diagnóstico** muestra el texto general. Puede desplazarse por él y leerlo. Ese texto se usa para guardar o compartir.

En el informe de un error concreto, lea el contenido en **Detalles técnicos**. En `main`, la exportación desde la tarjeta de **Inicio** se abre sin una vista previa completa. Guarde el archivo y revíselo si quiere comprobar el contenido antes de compartirlo. En el candidato 2.4g, la tarjeta abre una vista previa completa y **Guardar** y **Compartir** usan el mismo texto que se muestra en ella.

En `main`, **Exportar el registro del transporte** ofrece las acciones de salida sin una vista previa completa. El informe se genera al exportar y puede variar entre exportaciones. En el candidato 2.4g, la opción prepara una vista previa y **Guardar** y **Compartir** usan el texto preparado que se muestra. Si vuelve a abrir la exportación, revise el nuevo contenido.

En el candidato local integrado, el idioma elegido se aplica a las etiquetas de las acciones en la interfaz. El texto técnico del informe general y de los informes de errores individuales sigue en ruso. La vista previa técnica muestra el mismo texto que el archivo TXT guardado o compartido.

### Qué información puede contener un informe

- Modelo del dispositivo, versión de Android y datos de compilación de la aplicación.
- Horas de los eventos e identificadores de sesión.
- Estado de VPN y datos disponibles sobre la configuración de conexión del sistema.
- Códigos de diagnóstico, métricas y etapa en que se produjo un error.

El diseño de los registros excluye el contenido del tráfico, las contraseñas, las direcciones de destino y los nombres de las consultas DNS. Aun así, los datos técnicos del dispositivo y de los eventos pueden ser sensibles. Revise el documento y compártalo únicamente con el destinatario que elija.

### Guardar un informe

1. Abra el tipo de informe que necesita.
2. Pulse **Guardar**.
3. Elija la ubicación y el nombre del documento en el selector de Android.
4. Espere al resultado.

«Informe guardado» significa que la aplicación terminó de escribir sin registrar un error. Abra el nuevo archivo de texto en la ubicación elegida. Compruebe que se puede leer y que contiene el informe que quería guardar. Si ya había un archivo con ese nombre, Android puede añadir un número entre paréntesis al nombre del nuevo archivo. Si vio una vista previa, compárela con el texto guardado. [Android Developers, crear un documento](https://developer.android.com/training/data-storage/shared/documents-files#create-file)

El informe general y los de errores individuales se preparan de antemano. Aunque cambie el historial original, el texto preparado puede contener datos anteriores.

### Compartir un informe

Pulse **Compartir** y decida a qué aplicación quiere dar acceso al archivo.

**La aplicación elegida puede acceder al archivo adjunto desde el momento de la selección.** Los pasos siguientes dependen de ella. Si le pide que elija un destinatario o confirme el envío, revise la selección. Puede que no solicite una confirmación adicional. adaptive-dpi no puede determinar si la aplicación leyó el archivo, guardó una copia o entregó el informe, ni si el destinatario lo leyó. [Android Developers, compartir archivos entre aplicaciones](https://developer.android.com/develop/ui/compose/sharing/send#send-binary-content)

Para enviar exactamente la copia revisada, guarde y abra el archivo como se indica arriba. Abra la aplicación desde la que lo quiere enviar, adjunte ese mismo archivo, compruebe el destinatario y envíe el mensaje.

### Qué ocurre al cancelar

| Cuándo cancela o se detiene | Qué ocurre |
|---|---|
| Antes de pulsar **Guardar** o **Compartir** | Se cierra el diálogo de exportación y no empieza una nueva operación de salida. |
| En el selector de ubicación de Android, antes de la escritura | No empieza la escritura. Para un informe preparado normalmente, la aplicación solicita eliminar la copia temporal. |
| En el selector de ubicación, si se detectó una operación de guardado anterior interrumpida | El informe preparado puede conservarse para que vuelva a intentar guardarlo. |
| Al cerrar el selector de aplicaciones antes de elegir una | El adjunto temporal que preparó adaptive-dpi puede quedarse en el dispositivo. |
| Después de elegir una aplicación para compartir | La aplicación elegida ya puede haber accedido al archivo o guardado una copia. Cerrar la ventana no permite determinar si hubo envío, entrega o lectura. |
| En el diálogo que ofrece repetir el guardado | La aplicación descarta el reintento y solicita eliminar la copia preparada local. |

Al cancelar las opciones de exportación de un error individual, vuelve a sus detalles. Si cierra después el diálogo del error, la aplicación intenta marcar ese evento como revisado.

### Si no se completa el guardado

| Resultado | Cómo interpretarlo |
|---|---|
| Informe guardado | La aplicación terminó la escritura sin registrar un error. Abra el archivo y compruebe su contenido. |
| No se pudo guardar el informe | La aplicación registró un error en el intento. El documento elegido puede contener datos parciales. |
| Se desconoce el resultado de la escritura del informe | El resultado del intento no se pudo confirmar. Esto puede detectarse incluso antes de que el proveedor de documentos reciba datos. Compruebe el archivo antes de decidir si hace falta guardar otra vez. |

Si se cierra la aplicación o hay un error, el documento puede estar vacío, incompleto o ya completo.

1. Compruebe el documento en la ubicación seleccionada.
2. Si aparece **Volver a intentar guardar**, decida si necesita repetir la operación. Ante un resultado desconocido, ese diálogo puede ser la indicación visible de que debe comprobar el documento.
3. Use la opción para volver a guardar el mismo informe general o de un error concreto si se conserva el texto preparado. Si aparece **Vista previa del informe** al recuperar una copia en el candidato, revise el texto antes de elegir la salida.
4. Si aparece «El informe ya no está disponible», prepare otro si lo necesita.

Una escritura iniciada no se repite automáticamente. La opción de repetir depende de que se conserve la copia temporal y se pueda recuperar el estado de la operación. **Cerrar el diálogo de reintento equivale a rechazarlo.** Si necesita conservar esa copia para repetir la operación, mantenga abierto el diálogo.

Un nuevo guardado puede crear otro documento externo. También puede quedar una entrada sobre el error de exportación en el **Registro de errores**.

### Qué ocurre con las copias temporales y externas

Al abrir adaptive-dpi, la aplicación comprueba los informes temporales y adjuntos. También revisa los temporales cuando prepara otro informe o un adjunto. En esas revisiones puede intentar borrar los archivos temporales que cumplan los requisitos y tengan más de 24 horas. Las 24 horas son un umbral de revisión, no un plazo garantizado de borrado.

Los límites de almacenamiento pueden hacer que se eliminen algunas copias antes. Los archivos asociados a una exportación sin terminar pueden permanecer más tiempo.

**Los documentos guardados y las copias de los destinatarios se gestionan fuera de adaptive-dpi.** Borrar un registro, rechazar un reintento o cerrar un aviso deja esas copias intactas. Si copió texto al portapapeles, su conservación depende del sistema y de las aplicaciones que lo usen.

## 9. Preguntas frecuentes

### La VPN está activa, pero la aplicación que necesito sigue sin funcionar. ¿Qué compruebo?

Compruebe el modo activo. Una sesión de prueba deja el tráfico de otras aplicaciones en su ruta habitual. Si usa un modo experimental, revise el estado, las conexiones que abarca y los avisos de **Diagnóstico**.

### Se registró tráfico en ambos sentidos. ¿Ya funciona el servicio que necesito?

Se confirmó que hubo envío y recepción de datos. Pruebe la acción que quería realizar y compruebe si recibe el contenido esperado.

### ¿Por qué sigo sin Internet después de detener la VPN?

Tras una detención normal, **Inicio** muestra «VPN desactivada». Revise la opción de Android que bloquea conexiones sin VPN. También puede haber otros problemas de red.

### ¿Por qué no recibí ninguna notificación sobre el problema?

Revise el permiso y las categorías de notificaciones de Android. Consulte el **Registro de errores**. Si se repite un evento, puede que no se emita un nuevo aviso.

### ¿Por qué vi un aviso de fallo después de cerrar yo la aplicación?

La aplicación puede haber detectado una sesión anterior que quedó sin cerrar. Esa entrada por sí sola no establece la causa exacta.

### ¿Por qué sigue habiendo datos en un informe después de borrar el registro de eventos de VPN?

El informe puede haberse preparado antes del borrado o incluir datos de los otros registros. Borrar el registro de eventos de VPN conserva los otros registros, las copias preparadas y los documentos externos.

### ¿Qué hago si desconozco el resultado de una acción?

Compruebe el estado actual y los avisos. Si la VPN sigue deteniéndose, espere. Si persiste la demora, siga **Desconectar la VPN desde Android**. Si la liberación de recursos sigue sin confirmarse, el inicio queda bloqueado. Consulte la sección 3.

Si no sabe si se guardó un informe, compruebe el documento antes de repetir la operación. Si ya eligió una aplicación para compartir, esta puede haber obtenido acceso al archivo. Consulte el estado en esa aplicación: cerrar el selector no confirma la cancelación del envío.
