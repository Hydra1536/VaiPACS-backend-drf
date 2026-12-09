"""Synthetic brain MRI DICOM generator for VaiPacs demos and tests (no Django imports).

Anatomy comes from the BrainWeb simulated brain database (McGill University), a
simulated normal brain: it is not a real patient. ``loadBrainModel()`` downloads
the subject 04 discrete (crisp) model once (0.5 mm, 362x434x362 raw bytes, gzip,
~3.4 MB) from

    https://brainweb.bic.mni.mcgill.ca/cgi/brainweb1?do_download_alias=subject04_crisp
    &format_value=raw_byte&zip_value=gnuzip&who_registered=<name>
    &download_for_real=%5BStart+download%21%5D

reduces it to 1 mm (181x217x181) and caches it in ``backend/.cache/brainweb/``
(git-ignored). The same 1 mm model ships in ``data/subject04_crisp_1mm.npz`` and is
used without a download when the cache is empty (updated 2026-12-05). If that fails
it uses a deterministic procedural phantom with the
same grid and labels: 0 background, 1 CSF, 2 grey matter, 3 white matter, 4 fat,
5 muscle, 6 muscle/skin, 7 skull, 8 vessels, 9 around fat, 10 dura, 11 bone marrow.

BrainWeb citation (required when BrainWeb data is used):
    C.A. Cocosco, V. Kollokian, R.K.-S. Kwan, A.C. Evans. BrainWeb: Online
    Interface to a 3D MRI Simulated Brain Database. NeuroImage 5(4) S425, 1997.
    D.L. Collins et al. Design and Construction of a Realistic Digital Brain
    Phantom. IEEE TMI 17(3) 463-468, 1998.
    R.K.-S. Kwan, A.C. Evans, G.B. Pike. MRI simulation-based evaluation of
    image-processing and classification methods. IEEE TMI 18(11) 1085-97, 1999.
    B. Aubert-Broche, A.C. Evans, D.L. Collins. A new improved version of the
    realistic digital brain phantom. NeuroImage 32(1) 138-145, 2006.

Contrasts are synthesized per tissue (T1/T2/T2*/PD/ADC at ~1.5 T) with a smooth
bias field, Rician noise and a light blur; each ``seed`` varies pose (shift,
scale, rotation), noise, bias, white-matter spots, microbleeds and the stroke
lesion. Output: 256x256 MONOCHROME2, 16-bit (12 stored), Explicit VR Little
Endian, MR Image Storage. Self-check: ``python -m app_imaging.synthetic.selfcheck``.
"""

from .dicomio import CORRUPT_KINDS, corrupt, datasetToBytes
from .model import BrainModel, loadBrainModel
from .study import LESION_CHOICES, SLOTS, buildStudy

__all__ = [
    "CORRUPT_KINDS",
    "LESION_CHOICES",
    "SLOTS",
    "BrainModel",
    "buildStudy",
    "corrupt",
    "datasetToBytes",
    "loadBrainModel",
]
