cat > setup.py <<'PY'
from setuptools import setup

setup(
    name="boy-audio-engine",
    version="2.0.0",
    description="BOY Audio Engine",
    author="DevRixStudio",
    license="MIT",
    py_modules=["boy"],
    python_requires=">=3.9",
    install_requires=[],
)
PY
