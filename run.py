"""Entrada: python run.py

threaded=True es OBLIGATORIO: los workers del runner viven en threads
del mismo proceso y el dev server tiene que poder seguir sirviendo la
UI mientras el bot navega.
"""

from antibrow_controller import create_app

app = create_app()

if __name__ == "__main__":
    app.run(debug=True, threaded=True)
