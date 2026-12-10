# Monitor Mercados

Aplicación Streamlit para revisar mercados de Chile y globales, rentabilidades de multifondos, noticias oficiales y expectativas económicas.

## Ejecutar

```bash
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

La aplicación usa Streamlit 1.68.0. Se validó con Python 3.12. No necesita `tvDatafeed` para arrancar: su uso en el motor es opcional y la dependencia Git que bloqueaba la instalación ya no forma parte de `requirements.txt`.

En Streamlit Community Cloud, el módulo de entrada sigue siendo `app.py`. Los archivos `context_ui.py`, `context_tools.py`, `reporting.py`, `news_data.py`, `expectations_data.py` y la carpeta `data/` deben acompañarlo en la raíz del repositorio. No se requieren secretos para las fuentes públicas incorporadas.

## Vistas

| Vista | Función |
|---|---|
| Monitor de mercados | Divisas, materias primas, curvas de tasas, bolsas y volatilidad; cambios diarios, MTD y YTD con fecha efectiva y fuente. USD/CLP intradía opcional. |
| Multifondos diario | Retorno del día seleccionado, nominal y real UF, lectura diferenciada A–E y antecedentes de mercado. |
| Multifondos mensual | Mes seleccionado, estado MTD/cerrado/parcial, fechas exactas e historial hasta ese mes. |
| Multifondos anual | Año seleccionado, curva acumulada y tarjetas consistentes; los datos ausentes interrumpen el acumulado. |
| Noticias y expectativas | Noticias por semana, mes o rango; EEE/EOF; historia comparable; agenda oficial. |
| Comparar AFP | Mismo fondo y cierres para todas las AFP disponibles; retornos nominales y reales en UF. |

El corte del panel lateral limita las observaciones de precios y los resultados mostrados. En noticias se filtra la fecha de publicación. En expectativas históricas se selecciona la última edición completa del cuadro publicada al corte. La agenda siempre muestra próximos eventos desde hoy. Las secciones se descargan al abrirlas y tienen cachés independientes.

## Fuentes y disponibilidad

- [Superintendencia de Pensiones](https://www.spensiones.cl/apps/rentabilidad/getRentabilidad.php): valores cuota y patrimonio por AFP y fondo.
- [Base de Datos Estadísticos del Banco Central](https://si3.bcentral.cl/Siete/): UF, dólar observado, tasas y cuadros públicos EEE/EOF.
- [Encuestas económicas BCCh](https://www.bcentral.cl/areas/encuestas-economicas): documentación y publicaciones de encuestas.
- [Comunicados Fed](https://www.federalreserve.gov/feeds/press_monetary.xml) y [calendario FOMC](https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm).
- [Prensa del BCCh](https://www.bcentral.cl/es/web/banco-central/noticias-y-publicaciones/prensa) y [calendario de política monetaria y financiera](https://www.bcentral.cl/noticias-y-publicaciones/prensa/calendario-de-politica-monetaria-y-financiera).
- [Calendario BLS](https://www.bls.gov/schedule/news_release/bls.ics).
- Yahoo Finance para cotizaciones identificadas por ticker. Las limitaciones de cobertura se muestran en el panel de calidad.

Cada fuente conserva su fecha de observación o publicación. La fecha de consulta es independiente. Los fallos no reemplazan valores por ceros. Las noticias y encuestas conservan el último resultado válido y disponen de un respaldo mínimo verificado, fechado y enlazado en `data/`. Cuando se utiliza ese respaldo se indica expresamente; no se presenta como una descarga en vivo.

El respaldo es una contingencia limitada. No pretende cubrir todas las noticias de cada semana o mes. Las fuentes oficiales pueden cambiar de formato o bloquear temporalmente las descargas; en esos casos se muestra el error y el último dato válido. Los cachés generados en `datos_publicos/` son locales al proceso y no se suben a Git.

## Cómo se interpretan los resultados

### Multifondos y referencias de mercado

El agregado A–E es una estimación propia construida con las AFP disponibles. Pondera retornos diarios por patrimonio del cierre anterior y compone esos retornos para obtener los acumulados. No se etiqueta como rentabilidad agregada oficial ni como resultado personal de un afiliado. El comparador por AFP usa el valor cuota de esa AFP; no descuenta comisiones personales.

La rentabilidad real requiere UF observada en los cierres pertinentes. Un valor cuota o UF ausente deja el cálculo como N/D. No se interpola, no se completa con cero y no se salta un hueco en la curva.

MTD y YTD exigen un cierre inicial cercano al fin del mes/año anterior. El umbral es configurable y usa días laborables; no constituye un calendario exhaustivo de feriados. Los períodos incompletos muestran sus fechas y estado. El filtro histórico usa las series descargadas hoy: no es una base de versiones publicadas en cada fecha histórica.

Si no hay nivel observado del IPSA, la eventual aproximación ECH convertido a CLP aparece como **proxy, no nivel IPSA**. No se empalman ambos niveles. Los ETF de referencia conservan su nombre; no sustituyen la composición de la cartera de una AFP.

Las lecturas por fondo describen el resultado y mecanismos condicionales de mercado. Una atribución cuantitativa exigiría posiciones, duración, moneda y coberturas. No se asignan aportes exactos a una noticia ni se generan señales automáticas de compra o cambio de fondo.

### Expectativas

EEE y EOF son encuestas: sus medianas no son probabilidades de mercado. El valor anterior y el cambio sólo se calculan con la edición inmediatamente anterior y el mismo indicador, unidad y período objetivo. Los horizontes móviles no se comparan si apuntan a fechas distintas. Los deciles reflejan dispersión de respuestas; no son intervalos de confianza del dato futuro.

Cuando la fuente mensual no acredita un día de publicación, se conserva la precisión mensual. Para cortes históricos se usa el fin del mes como límite conservador. Una encuesta publicada después de un anuncio no se utiliza como expectativa previa de ese anuncio. El código incluye validaciones para una comparación de sorpresa; la UI no muestra sorpresas numéricas si no existe una correspondencia verificable entre anuncio y expectativa.

El apartado Fed enlaza [CME FedWatch](https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html) y permite cargar capturas CSV propias. **No hay conexión automática a CME.** Los archivos se validan por reunión, hora con zona, límites de rangos, ausencia de solapamientos y suma de probabilidades de 100%. Se comparan dos capturas de la misma reunión; una fila omitida no se asume igual a cero.

## Exportaciones

Cada vista exporta el período y filtros seleccionados en HTML autocontenido, con fuentes, fechas y advertencias aplicables. Los retornos, expectativas y comparación AFP pueden descargarse en CSV. El HTML escapa textos provenientes de fuentes externas; el CSV neutraliza texto que pudiera ejecutarse como fórmula en una hoja de cálculo.

## Validación

```bash
python -m unittest discover -s tests -v
python -m compileall -q app.py sp_data.py news_data.py expectations_data.py context_ui.py context_tools.py reporting.py
```

Las pruebas verifican cálculos de períodos, faltantes, coherencia de curvas, aislamiento de fuentes, formatos oficiales, temporalidad de expectativas, cachés, exportaciones y navegación Streamlit. Los datos sintéticos utilizados en pruebas no se incluyen en la interfaz de producción. La disponibilidad externa se comprueba aparte y puede cambiar.

## Archivos

| Archivo | Responsabilidad |
|---|---|
| `app.py` | Navegación, mercados, multifondos y comparación AFP. |
| `sp_data.py` | Adquisición, calidad, períodos y cálculos financieros. |
| `news_data.py` | Comunicados y calendarios oficiales con caché y respaldos. |
| `expectations_data.py` | EEE/EOF, historia y comparaciones temporales válidas. |
| `context_ui.py` | Panel de noticias, expectativas y agenda. |
| `context_tools.py` | Filtros de fechas e importación validada de probabilidades. |
| `reporting.py` | HTML autocontenido y CSV. |
| `data/` | Respaldo público mínimo, con fecha de verificación y URL original. |
| `tests/` | Pruebas deterministas y navegación con Streamlit AppTest. |
