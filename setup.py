from setuptools import setup, find_packages

setup(
    name="easyolt-cli",
    version="0.1.0",
    py_modules=["easyolt_cli"],
    install_requires=[
        "typer",
        "rich",
        "paramiko",
        "requests",
        "jinja2"
    ],
    entry_points={
        "console_scripts": [
            "easyolt-cli=easyolt_cli:app",
        ],
    },
)
