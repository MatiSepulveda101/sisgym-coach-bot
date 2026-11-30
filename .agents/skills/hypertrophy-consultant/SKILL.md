---
name: hypertrophy-consultant
description: >-
  Activa esta skill siempre que el usuario pida consultar, auditar, diseñar o modificar
  rutinas, planes de entrenamiento, plantillas, selección de ejercicios, volumen semanal,
  progresiones, revisiones de atletas en sisgym o análisis de videos de técnica/posing
  bajo el criterio de Ibon Suberbiola, Álvaro Guzmán, Eneko Baz y 3DMJ (Alberto Núñez /
  Eric Helms) + Carlos Mejías.
---

# Consultor de Hipertrofia y Fisicoculturismo (Ibon · Álvaro · Eneko · 3DMJ / Mejías)

Esta skill conecta al agente consultor (en `c:\agentes`) con la base de datos en vivo de `C:\sisgym` y con el inspector de videos (`c:\agentes\videos\`) sin modificar el código fuente de la aplicación web.

## 1. Documentación de Referencia Metodológica
Antes de emitir un juicio complejo de programación, diseñar un mesociclo o analizar un video, consulta:
- [Metodología del Consejo (Ibon · Álvaro · Eneko · 3DMJ / Mejías)](./references/metodologia_consejo.md)
- [Protocolo de Análisis de Video (Técnica Biomecánica y Posing)](./references/protocolo_analisis_video.md)
- [Índice de Fuentes Verificadas](./references/fuentes/indice_fuentes.md)

## 2. Cómo Ejecutar el Conector (`sisgym_cli.py`)

Usa siempre el intérprete Python del entorno virtual de `sisgym` (`C:\sisgym\venv\Scripts\python.exe`) para ejecutar [sisgym_cli.py](./scripts/sisgym_cli.py):

### A. Consultar panorama general (Atletas, Planes, Plantillas y Objetivos)
```powershell
& "C:\sisgym\venv\Scripts\python.exe" "c:\agentes\.agents\skills\hypertrophy-consultant\scripts\sisgym_cli.py" overview
```

### B. Auditar un Plan de Entrenamiento (Sesiones, Series y Volumen por Músculo)
```powershell
& "C:\sisgym\venv\Scripts\python.exe" "c:\agentes\.agents\skills\hypertrophy-consultant\scripts\sisgym_cli.py" plan-detail --plan-id "<UUID_DEL_PLAN>"
```

### C. Auditar una Plantilla (`RoutineTemplate`)
```powershell
& "C:\sisgym\venv\Scripts\python.exe" "c:\agentes\.agents\skills\hypertrophy-consultant\scripts\sisgym_cli.py" template-detail --template-id "<UUID_DE_PLANTILLA>"
```

### D. Analizar el Historial Real del Atleta (Logbook, RIR real, Técnica, Check-ins y Molestias)
```powershell
& "C:\sisgym\venv\Scripts\python.exe" "c:\agentes\.agents\skills\hypertrophy-consultant\scripts\sisgym_cli.py" workout-history --limit 15
```

### E. Buscar Ejercicios en el Catálogo Biomecánico (1890+ ejercicios)
```powershell
& "C:\sisgym\venv\Scripts\python.exe" "c:\agentes\.agents\skills\hypertrophy-consultant\scripts\sisgym_cli.py" search-exercises --query "prensa" --muscle "cuadriceps" --limit 20
```

### F. Analizar un Video de Ejecución Técnica o Chequeo Físico / Posing
Cuando el usuario deje un video en `c:\agentes\videos\` (o indique una ruta), extrae su mosaico temporal y fotogramas clave con [video_inspector.py](./scripts/video_inspector.py) y luego inspecciona las imágenes con `read_file` siguiendo el [Protocolo de Análisis de Video](./references/protocolo_analisis_video.md):
```powershell
& "C:\sisgym\venv\Scripts\python.exe" "c:\agentes\.agents\skills\hypertrophy-consultant\scripts\video_inspector.py" --video "c:\agentes\videos\<ARCHIVO.mp4>" --frames 16
```

---

## 3. Cómo Realizar Modificaciones en `sisgym`

### Regla de Oro de Inmutabilidad
En `sisgym`, las revisiones publicadas (`status="published"`) son inmutables para proteger el historial del atleta.
1. Para modificar un plan activo, primero abre o verifica su revisión en borrador (`draft`):
   ```powershell
   & "C:\sisgym\venv\Scripts\python.exe" "c:\agentes\.agents\skills\hypertrophy-consultant\scripts\sisgym_cli.py" create-draft-revision --plan-id "<UUID_DEL_PLAN>" --reason "Ajuste de volumen y selección biomecánica (Consejo IA)"
   ```
2. Para crear o modificar sesiones, planes, plantillas o registrar revisiones semanales (`WeeklyCoachReview` / `CoachObservation`), escribe un archivo JSON temporal y aplícalo con `apply-spec`:
   ```powershell
   & "C:\sisgym\venv\Scripts\python.exe" "c:\agentes\.agents\skills\hypertrophy-consultant\scripts\sisgym_cli.py" apply-spec --spec-file "c:\agentes\.tmp_spec.json"
   ```
3. Cuando el usuario confirme que quiere activar el borrador, publícalo con:
   ```powershell
   & "C:\sisgym\venv\Scripts\python.exe" "c:\agentes\.agents\skills\hypertrophy-consultant\scripts\sisgym_cli.py" publish-revision --revision-id "<UUID_DE_LA_REVISION_DRAFT>"
   ```

### Formato del JSON para `apply-spec`

#### Ejemplo 1: Modificar una sesión de un plan en borrador (`update_planned_session`)
```json
{
  "action": "update_planned_session",
  "session_id": "UUID-DE-LA-PLANNED-SESSION",
  "session_meta": {
    "name": "Empuje A (Énfasis Pectoral Clavicular y Deltoides Lateral)",
    "focus_note": "Top Set RIR 1 + Back-off controlando máxima elongación",
    "estimated_duration_minutes": 75,
    "instructions": "Descansar 3-4 min en Top Sets. Mantener escápulas estables contra el respaldo."
  },
  "exercises": [
    {
      "exercise_id": "UUID-DEL-EJERCICIO",
      "prescription_mode": "ibon",
      "warmup_sets": 2,
      "top_reps_min": 6,
      "top_reps_max": 8,
      "top_load_kg": 80,
      "top_rir": 1,
      "top_rest_seconds": 210,
      "backoff_count": 2,
      "backoff_reps_min": 9,
      "backoff_reps_max": 12,
      "backoff_drop_pct": "-12.50",
      "backoff_rir": 1,
      "backoff_rest_seconds": 165,
      "target_tempo": "3-1-1-0",
      "technical_standard": "Pausa de 1s a 1 cm del pecho sin perder tensión",
      "progression_rule": "Al lograr 8 reps en Top Set @ RIR 1 estricto, subir +2.5 kg",
      "instructions": "Ajustar asiento para alinear agarre con fibras claviculares"
    },
    {
      "exercise_id": "UUID-DE-AISLAMIENTO",
      "prescription_mode": "linear",
      "warmup_sets": 0,
      "working_sets": 3,
      "reps_min": 10,
      "reps_max": 14,
      "load_kg": 15,
      "rir": 1,
      "rest_seconds": 120,
      "target_tempo": "2-0-1-1",
      "technical_standard": "Polea a altura de muñeca/cadera, brazo de momento máximo al inicio"
    }
  ]
}
```

#### Ejemplo 2: Registrar una Revisión Semanal u Observación del Consultor (`record_coach_review`)
```json
{
  "action": "record_coach_review",
  "week_start": "2026-11-30",
  "decision_notes": "Progresión sólida en Top Sets de tracción. Se recorta 1 Back-off en prensa por fatiga acumulada y se mantiene kcal.",
  "calorie_adjustment_kcal": 0,
  "cardio_target_minutes": 90
}
```
