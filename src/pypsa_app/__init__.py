"""PyPSA App."""

import os
from importlib.metadata import version

# pypsa loads a `.env` found from the working directory upwards into os.environ
# on import. Settings read only the env file that is named.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

__version__ = version("pypsa-app")

__all__ = ["__version__"]
