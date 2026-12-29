"""Processo de sessão simulada com o HD de teste no lugar do verdadeiro."""

import sys

from helpers import FakeProbe
from memoria_ferroviaria.simulation import worker

if __name__ == "__main__":
    worker.main(sys.argv[1], FakeProbe())
