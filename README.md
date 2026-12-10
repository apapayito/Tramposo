# Asistente IA de Pantalla en Tiempo Real (Ollama + Python)

Asistente de escritorio para Windows que vigila la pantalla (o una región seleccionada) en tiempo real, detecta preguntas mediante OCR local en español (`PP-OCRv6` en CPU, **0 MB de VRAM**) y consulta a `qwen3:8b` en **Ollama** para resaltar la opción correcta directamente sobre la pantalla y mostrar la respuesta en un panel flotante.

## Cómo iniciarlo

1. Asegúrate de tener **Ollama** abierto en segundo plano.
2. Haz doble clic en **`iniciar_asistente.bat`** (abre el asistente sin ventana negra de consola).
   - O desde terminal:
     ```powershell
     .\.venv\Scripts\python.exe main.py
     ```

## Controles y Atajos Globales

Los atajos funcionan **aunque estés dentro del navegador** sin necesidad de cambiar de ventana:

| Botón / Atajo | Función |
| :--- | :--- |
| **`F7`** | **Ocultar o volver a mostrar la barra flotante superior** sin detener el asistente |
| **`F8`** | Pausar o reanudar la vigilancia en tiempo real |
| **`F9`** | Forzar lectura y análisis inmediato |
| **`F10`** | Arrastrar con el ratón para elegir solo una zona de cualquier monitor (`ESC` cancela) |
| **`F11`** | **Copiar la respuesta actual al portapapeles** para pegarla (`Ctrl+V`) y editarla |
| **`Mon`** | Volver a pantalla completa o alternar entre tu Monitor Principal y tu Monitor Secundario |
| **`Ráp` / `Raz`** | Alternar entre modo rápido (`think=False`) y razonamiento profundo (`think=True`) |
| **`—` / `✕`** | Minimizar el panel flotante o cerrar el programa |

## Características técnicas clave

- **Anti-bucle de captura (`WDA_EXCLUDEFROMCAPTURE`):** Tanto los recuadros verdes de resaltado como el panel flotante son invisibles para las capturas de pantalla internas, por lo que puedes colocar el panel donde quieras sin que la IA se lea a sí misma.
- **Click-through:** Puedes hacer clic directamente sobre las opciones resaltadas en tu navegador a través del recuadro verde.
- **Optimización de VRAM (`num_ctx=2048`):** Ajustado específicamente para tarjetas de **8 GB de VRAM** (RTX 4060) para evitar desbordamiento de memoria cuando hay otras aplicaciones abiertas.
