from enum import Enum


class AppBaseEnum(Enum):
    @classmethod
    def valExists(cls, value: str) -> bool:
        return value in (member.value for member in cls)

    @classmethod
    def getValues(cls) -> list[str]:
        return [member.value for member in cls]
