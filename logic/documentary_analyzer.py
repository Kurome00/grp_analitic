from typing import Optional

from core.lifetimes import (
    add_years,
    driving_parts_remaining,
    parse_date,
    years_between,
)


class DocumentaryAnalyzer:
    """Анализатор сроков службы оборудования по заменяемым запчастям"""

    def __init__(self, norms_db):
        self.norms_db = norms_db

    _parse_date = staticmethod(parse_date)

    def get_norm_for_equipment(self, equipment_name: str,
                               equipment_id: Optional[int] = None,
                               install_date: Optional[str] = None) -> Optional[float]:
        """Эффективный срок службы оборудования по заменяемым запчастям.

        Оборудование не имеет собственного срока; срок равен минимальному
        сроку службы заменяемых запчастей. None — если заменяемых запчастей
        нет.
        """
        if equipment_id is not None:
            effective = self.get_effective_norm(equipment_id, install_date)
            if effective is not None:
                return float(effective)
        return None

    def get_effective_norm(self, equipment_id: int, install_date: str) -> Optional[float]:
        """Эффективный срок службы по запчастям (принцип 'слабого звена').

        Учитываются только заменяемые детали (со звездой в альбоме, срок
        службы которых 5 лет). Для каждой такой запчасти срок окончания =
        дата установки запчасти + норма запчасти. Дата установки запчасти
        по умолчанию = дата установки оборудования. Результат = срок
        окончания самой 'слабой' запчасти относительно даты установки
        оборудования. Может быть отрицательным (запчасть уже просрочена).
        None — если заменяемых запчастей нет.
        """
        parts = self.norms_db.get_equipment_parts_full(equipment_id)
        if not parts:
            return None

        equip_install = self._parse_date(install_date)
        active_norms = []
        for _ep_id, _part_id, _pname, pnorm, p_install, p_removal, _pnumb, is_repl in parts:
            if p_removal or not is_repl:
                continue
            try:
                active_norms.append(float(pnorm))
            except (TypeError, ValueError):
                continue

        if not active_norms:
            return None

        # Нет даты установки оборудования (например, в каталоге) —
        # срок службы полностью определяется запчастями.
        if equip_install is None:
            return min(active_norms)

        expiries = []
        for _ep_id, _part_id, _pname, pnorm, p_install, p_removal, _pnumb, is_repl in parts:
            if p_removal or not is_repl:
                continue
            expiry = add_years(self._parse_date(p_install) or equip_install, pnorm)
            if expiry is not None:
                expiries.append(expiry)

        if not expiries:
            return None
        return years_between(min(expiries), equip_install)

    def get_remaining_life(self, equipment_id: int, install_date: str) -> Optional[float]:
        """Оставшийся срок службы оборудования, лет.

        Оборудование не имеет собственного срока: его срок равен
        минимальному оставшемуся сроку службы среди заменяемых запчастей
        (со звездой в альбоме, срок службы 5 лет). None — если активных
        заменяемых запчастей нет.
        """
        parts = self.norms_db.get_equipment_parts_full(equipment_id)
        if not parts:
            return None

        remaining = driving_parts_remaining(parts)
        return min(remaining) if remaining else None
