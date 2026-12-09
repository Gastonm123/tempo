"""Interfaz `Terminal`: todo lo que la CLI pregunta y muestra pasa por aca.

La interpretacion de lo que se tipea vive en funciones puras (`read_choice`,
`read_yes_no`, `read_y_n`), asi las implementaciones la comparten sin heredar codigo.
"""

from __future__ import annotations

import shutil
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class Picked:
    """Se eligio una opcion de la lista."""

    index: int


@dataclass(frozen=True, slots=True)
class Typed:
    """Se escribio uno de los nombres aceptados que no esta en la lista."""

    text: str


type Choice = Picked | Typed

type Validator = Callable[[str], str | None]
"""Devuelve el motivo por el que una respuesta no sirve, o None si sirve."""


class Terminal(Protocol):
    def write(self, text: str) -> None:
        """Muestra una linea."""
        ...

    def error(self, text: str) -> None:
        """Muestra un mensaje de error."""
        ...

    def width(self) -> int:
        """Ancho disponible en caracteres."""
        ...

    def text(self, prompt: str, default: str = "", validate: Validator | None = None) -> str:
        """Pide un texto. Enter sin escribir nada devuelve `default`, que no se muestra.

        Con `validate`, muestra el motivo y repite la pregunta mientras la
        respuesta no sirva.
        """
        ...

    def choose(self, prompt: str, options: Sequence[str], *, title: str,
               names: Sequence[str] = ()) -> Choice:
        """Muestra `title` y debajo una lista numerada, y pide elegir una opcion.

        Acepta el numero o el texto exacto de una opcion (Picked), o uno de
        `names` que no este en la lista (Typed). Repite la pregunta hasta obtener
        una respuesta valida.
        """
        ...

    def confirm(self, prompt: str) -> bool:
        """Pregunta si o no. Enter sin escribir nada es "no"."""
        ...

    def confirm_yn(self, prompt: str) -> bool:
        """Pregunta [y/n]: acepta solo y, Y, n o N y repite la pregunta ante
        cualquier otra respuesta, tambien Enter sin escribir nada."""
        ...


# --- Interpretacion pura de respuestas -------------------------------------


def read_choice(answer: str, options: Sequence[str], names: Sequence[str]) -> Choice | None:
    """None = respuesta invalida (hay que volver a preguntar)."""
    value = answer.strip()
    if value.isdigit() and 1 <= int(value) <= len(options):
        return Picked(int(value) - 1)
    if value in options:
        return Picked(list(options).index(value))
    if value in names:
        return Typed(value)
    return None


def read_yes_no(answer: str) -> bool | None:
    """None = respuesta invalida."""
    value = answer.strip().lower()
    if value in ("s", "si", "sí", "y", "yes"):
        return True
    if value in ("", "n", "no"):
        return False
    return None


def read_y_n(answer: str) -> bool | None:
    """None = respuesta invalida."""
    value = answer.strip()
    if value in ("y", "Y"):
        return True
    if value in ("n", "N"):
        return False
    return None


def choice_lines(title: str, options: Sequence[str]) -> list[str]:
    return [f"{title}:",
            *(f"  {number}) {option}" for number, option in enumerate(options, start=1))]


INVALID_OPTION = "Opcion invalida."
INVALID_YES_NO = "Responde s o n."
INVALID_Y_N = "Responde y o n."


# --- Implementaciones ------------------------------------------------------


class PosixTerminal(Terminal):
    """Terminal real: lee de stdin y escribe en stdout/stderr."""

    def write(self, text: str) -> None:
        print(text)

    def error(self, text: str) -> None:
        print(f"Error: {text}", file=sys.stderr)

    def width(self) -> int:
        return shutil.get_terminal_size().columns

    def text(self, prompt: str, default: str = "", validate: Validator | None = None) -> str:
        while True:
            value = input(f"{prompt}: ").strip() or default
            problem = None if validate is None else validate(value)
            if problem is None:
                return value
            print(f"  {problem}")

    def choose(self, prompt: str, options: Sequence[str], *, title: str,
               names: Sequence[str] = ()) -> Choice:
        for line in choice_lines(title, options):
            print(line)
        while True:
            choice = read_choice(input(f"{prompt}: "), options, names)
            if choice is not None:
                return choice
            print(f"  {INVALID_OPTION}")

    def confirm(self, prompt: str) -> bool:
        while True:
            answer = read_yes_no(input(f"{prompt} [s/N]: "))
            if answer is not None:
                return answer
            print(f"  {INVALID_YES_NO}")

    def confirm_yn(self, prompt: str) -> bool:
        while True:
            answer = read_y_n(input(f"{prompt} [y/n]: "))
            if answer is not None:
                return answer
            print(f"  {INVALID_Y_N}")


class DummyTerminal(Terminal):
    """Para tests: responde con una lista guionada y registra todo lo mostrado."""

    def __init__(self, answers: Sequence[str] = (), width: int = 200) -> None:
        self._answers = list(answers)
        self._width = width
        self.lines: list[str] = []
        self.errors: list[str] = []

    @property
    def output(self) -> str:
        return "\n".join(self.lines)

    def _next(self, prompt: str) -> str:
        if not self._answers:
            raise AssertionError(f"el test no previó una respuesta para: {prompt!r}")
        answer = self._answers.pop(0)
        self.lines.append(f"{prompt}> {answer}")
        return answer

    def write(self, text: str) -> None:
        self.lines.append(text)

    def error(self, text: str) -> None:
        self.errors.append(text)

    def width(self) -> int:
        return self._width

    def text(self, prompt: str, default: str = "", validate: Validator | None = None) -> str:
        while True:
            value = self._next(prompt).strip() or default
            problem = None if validate is None else validate(value)
            if problem is None:
                return value
            self.lines.append(f"  {problem}")

    def choose(self, prompt: str, options: Sequence[str], *, title: str,
               names: Sequence[str] = ()) -> Choice:
        self.lines.extend(choice_lines(title, options))
        while True:
            choice = read_choice(self._next(prompt), options, names)
            if choice is not None:
                return choice
            self.lines.append(f"  {INVALID_OPTION}")

    def confirm(self, prompt: str) -> bool:
        while True:
            answer = read_yes_no(self._next(prompt))
            if answer is not None:
                return answer
            self.lines.append(f"  {INVALID_YES_NO}")

    def confirm_yn(self, prompt: str) -> bool:
        while True:
            answer = read_y_n(self._next(prompt))
            if answer is not None:
                return answer
            self.lines.append(f"  {INVALID_Y_N}")

    @property
    def unused_answers(self) -> list[str]:
        return list(self._answers)
