"""The **stand-in worker**: it moves each job of the job store through its life,
without parsing the document."""

from slm_ocr_contract.standin.worker import StandinWorker

__all__ = ["StandinWorker"]
