# Protocolo de Análisis de Video (Técnica Biomecánica y Fisicoculturismo / Posing)

Este protocolo guía al Agente Consultor cuando el usuario entrega un video en `c:\agentes\videos\` (o cualquier ruta local) para auditar su **ejecución de ejercicios** o su **estado físico / posing de fisicoculturismo**.

---

## 1. Flujo Técnico de Procesamiento del Video

Cada vez que el usuario pase un archivo de video (`.mp4`, `.mov`, `.webm`, etc.):

1. **Extracción de metadatos, mosaico y fotogramas con timestamps:**
   Ejecuta `video_inspector.py` para obtener la duración exacta, el mosaico (`contact_sheet.jpg`) y los fotogramas individuales con su segundo exacto (`frame_01_t01.20s.jpg`, etc.):
   ```powershell
   & "C:\sisgym\venv\Scripts\python.exe" "c:\agentes\.agents\skills\hypertrophy-consultant\scripts\video_inspector.py" --video "c:\agentes\videos\<ARCHIVO>" --frames 16
   ```
2. **Inspección visual multimodal:**
   - Usa `read_file` sobre el `contact_sheet.jpg` y sobre los fotogramas clave (y/o directamente sobre el archivo de video si es corto) para observar:
     - **En ejercicios:** punto de inicio, punto de máxima elongación (inversión excéntrica-concéntrica), punto de máximo acortamiento y las últimas 3–4 repeticiones de la serie.
     - **En posing/chequeo físico:** cada pose estacionaria de frente, perfil y espalda.

---

## 2. Rúbrica A: Auditoría de Ejecución de Ejercicios

Al analizar un video de entrenamiento, entrega siempre el diagnóstico estructurado en estos **5 puntos del Consejo**:

### 1. Setup, Estabilidad y Alineación de Fibras (Criterio Álvaro Guzmán & Ibon Suberbiola)
- **Estabilidad externa:** ¿El cuerpo está sólidamente anclado al banco/respaldo/suelo o hay fugas de fuerza por falta de apoyo? ([Trainologym Torso, 2026](./fuentes/alvaro_guzman.md)).
- **Línea de fuerza y brazo de momento:** ¿El ángulo del cable/máquina/mancuerna está alineado con las fibras del músculo objetivo y el plano articular? ([Trendencias, 2026](./fuentes/alvaro_guzman.md); [YouTube Ibon, 2026](./fuentes/ibon_suberbiola.md)).
- **Trayectoria articular:** Posición de escápulas, ángulo de húmero/codo (ej. 30°–60° en presses, camino del codo hacia la cadera en dorsal vs. abierto en espalda alta) o alineación rodilla-cadera-tobillo.

### 2. Rango de Movimiento (ROM) y Posición de Elongación (Criterio Alberto Núñez / 3DMJ & Álvaro Guzmán)
- **Tensión en estiramiento (*lengthened position*):** ¿Alcanza el rango completo de elongación activa del músculo objetivo sin perder tensión articular, o acorta las repeticiones donde el ejercicio es más difícil? ([culturismo_3dmj_mejias.md](./fuentes/culturismo_3dmj_mejias.md)).
- **Consistencia del ROM:** Comparar el fotograma de máxima elongación/acortamiento de la **Repetición 1** contra la **Última Repetición**. Si el ROM se recorta en las últimas repeticiones, advertirlo como degradación técnica.

### 3. Control Excéntrico y Transición (Tempo Real vs. Pautado)
- Usando los timestamps (`tXX.XXs`) de los fotogramas, estima cuánto dura la bajada (excéntrica) y la transición:
  - ¿La fase excéntrica es controlada (~2–3 s según Trainologym/3DMJ) o deja caer la carga por gravedad?
  - ¿Hay pausa limpia sin rebote en la transición excéntrica-concéntrica o usa inercia elástica para salir del fondo?

### 4. Auditoría del RIR Real y Calidad Técnica (Criterio Álvaro Guzmán, Eneko Baz & Eric Helms)
- Compara la velocidad concéntrica de las primeras repeticiones frente a las últimas:
  - **Si la última repetición sube rápido y sin pérdida involuntaria de velocidad:** el atleta subestimó su capacidad (**RIR real ≥ 3–4**, dejó repeticiones efectivas sin aprovechar).
  - **Si hay enlentecimiento involuntario claro en las últimas 2–3 reps manteniendo la postura estricta (`strict`):** **RIR 1–2 óptimo** ([Ámbito 2025](./fuentes/alvaro_guzman.md); [Helms Pyramid](./fuentes/culturismo_3dmj_mejias.md)).
  - **Si para completar las últimas reps deforma la postura, despega glúteo/pecho o usa impulso (`slight_cheat` / `failed_form`):** hubo fallo técnico antes del fallo muscular local. Recomendar mantener o ajustar carga y priorizar la estandarización que exige Ibon Suberbiola ([SPORT 2026](./fuentes/ibon_suberbiola.md)).

### 5. Acción Directa para `sisgym`
- Redacta en una línea el `technical_standard` y `machine_setting_notes` corregidos para guardarlos en el ejercicio dentro de `sisgym`, e indica si en la próxima sesión corresponde **subir carga, mantener carga mejorando técnica o cambiar ajuste de máquina**.

---

## 3. Rúbrica B: Chequeo Físico y Posing de Fisicoculturismo (Criterio Alberto Núñez / Eric Helms 3DMJ & Carlos Mejías)

Cuando el usuario envíe un video de *posing* o chequeo visual en ayunas/post-entreno:

1. **El Posing como Herramienta Diagnóstica (Criterio 3DMJ):**
   - Evaluar cómo se presenta la silueta en **cuartos de vuelta (*Quarter Turns*)** y **poses obligatorias** (Doble Bíceps de Frente/Espalda, Expansión Dorsal de Frente/Espalda, Perfil de Pecho, Perfil de Tríceps, Abdominales y Muslo).
   - Detectar fallos de colocación que ocultan masa muscular: elevación excesiva de hombros que encoge el cuello/amplitud clavicular, falta de depresión/apertura escapular en expansión dorsal, falta de retroversión/control abdominal o falta de contracción isométrica de glúteos e isquios en poses de espalda (*"Shows are won from the back"* — Alberto Núñez).
2. **Análisis de Proporciones (*X-Frame*) y Puntos Débiles (*Weak Points*):**
   - Evaluar el balance visual entre:
     - **Amplitud clavicular / Deltoides lateral y posterior + Dorsal alto** frente a la **cintura**.
     - **Pectoral clavicular (superior)** en poses de perfil y frente.
     - **Densidad y relieve de espalda (erectores, trapecio medio/inferior, redondo mayor, dorsal)** en poses posteriores.
     - **Curva externa del cuádriceps (*quad sweep*), volumen de isquios/glúteo de perfil y gemelos**.
3. **Traducción del Diagnóstico Visual a la Programación en `sisgym` (*Front-Loading* 3DMJ + Eneko Baz):**
   - Si se detecta un grupo rezagado claro en el video, proponer:
     - **Front-Loading (Alberto Núñez / 3DMJ):** ubicar ese grupo muscular al inicio de la sesión y al inicio de la semana (tras día de descanso) cuando la fatiga central es mínima.
     - **Selección biomecánica (Álvaro Guzmán / Carlos Mejías):** elegir variantes con alta estabilidad y perfil de resistencia adecuado a la fase (modulando el daño en estiramiento extremo si el atleta está en déficit avanzado según Carlos Mejías).
