"""Acts as a launcher.
Responsibilities will be:
1. Start the Streamlit server as a background process.
2. Bind the server to 127.0.0.1 so it is accessible only from the local machine.
3. Wait until the server is ready.
4. Open a pywebview window pointing to http://127.0.0.1:8501.
5. Shut down the Streamlit process when the desktop window closes."""

