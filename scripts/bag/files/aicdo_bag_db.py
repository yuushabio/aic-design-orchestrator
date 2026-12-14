"""Database stub for raw-mode BAG3 (no Virtuoso, no OpenAccess).

BAG master expects an OA or Skill database. aicdo only uses `gen_cell.py -raw` (GDS + CDL files),
which never touches the database, but BagProject() still instantiates one.
"""

from typing import Any, Sequence

from bag.interface.skill import SkillInterface


class NullDb(SkillInterface):
    def create_schematics(self, lib_name: str, sch_view: str, sym_view: str,
                          content_list: Sequence[Any]) -> None:
        raise NotImplementedError('OpenAccess is not available: use gen_cell.py -raw')

    def create_layouts(self, lib_name: str, view: str, content_list: Sequence[Any]) -> None:
        raise NotImplementedError('OpenAccess is not available: use gen_cell.py -raw')

    def close_all_cellviews(self) -> None:
        pass

    def import_gds_file(self, *args: Any, **kwargs: Any) -> None:
        raise NotImplementedError('OpenAccess is not available')
