"""What `streamlit run` starts: the pages of main.py, behind the guard."""

import streamlit as st
from starlette.middleware import Middleware

from app.guard import Guard

app = st.App("main.py", middleware=[Middleware(Guard)])
