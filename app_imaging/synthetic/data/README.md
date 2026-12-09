# Bundled brain model (synthetic demo images)

`subject04_crisp_1mm.npz` holds one array, `labels`: the BrainWeb 20-subject
anatomical model **subject 04, crisp** (Aubert-Broche et al., 2006), reduced from its
native 0.5 mm grid (362x434x362) to 1 mm by majority vote over 2x2x2 blocks
(`_downsample` in `../model.py`). Shape (181, 217, 181) (z, y, x), dtype uint8,
values 0..11: the 12 BrainWeb tissue labels (0 background, 1 CSF, 2 grey matter,
3 white matter, 4 fat, 5 muscle, 6 muscle/skin, 7 skull, 8 vessels, 9 around fat,
10 dura, 11 bone marrow).

It is a **simulated** head model. It contains no patient data, no images and no
DICOM metadata. `loadBrainModel()` uses it when no cached
`subject04_crisp_1mm.npy` exists, so `seed_all` makes the same anatomy in every
environment without a download (updated 2026-12-05).

## Citation and terms

Anatomy: BrainWeb simulated brain (Cocosco et al., NeuroImage 5(4) S425, 1997;
Collins et al., IEEE TMI 17(3) 463-468, 1998; Kwan et al., IEEE TMI 18(11)
1085-97, 1999; Aubert-Broche et al., NeuroImage 32(1) 138-145, 2006).

Source: BrainWeb, McConnell Brain Imaging Centre, Montreal Neurological Institute
(https://brainweb.bic.mni.mcgill.ca/). The BrainWeb site asks users to cite the
papers above and offers the data for research use. **The owner must confirm the
redistribution terms with BrainWeb before this repo is published publicly.**

## Regenerate

With network access, from `backend/`: first move the old
`subject04_crisp_1mm.npz` out of this folder (else `loadBrainModel` returns it and
never downloads). `allow_download=True` then downloads the 0.5 mm model once into
`.cache/brainweb/` and builds the 1 mm `.npy` there:

```
poetry run python -c "import numpy as np; from app_imaging.synthetic.model import loadBrainModel; m = loadBrainModel('.cache/brainweb', allow_download=True); assert m.source == 'brainweb', m.message; np.savez_compressed('app_imaging/synthetic/data/subject04_crisp_1mm.npz', labels=m.labels)"
```

If `.cache/brainweb/subject04_crisp_1mm.npy` already exists it is loaded as is.
Check that the new file round-trips (`np.load(..., allow_pickle=False)["labels"]`
equals the `.npy`) before committing it.
