# Data Formats

`neuromorphopy` writes three kinds of files: SWC files, a metadata CSV, and a download manifest CSV.

## SWC Files

The [SWC format](http://www.neuronland.org/NLMorphologyConverter/MorphologyFormats/SWC/Spec.html) is the standard format used by NeuroMorpho.org for storing neuron morphologies. Each neuron is represented as a series of connected points in 3D space.

### File Structure

Each non-comment line in an SWC file contains 7 fields:

```plaintext

n T x y z R P
```

Where:

- n: Point identifier (integer)
- T: Type (integer)
  - 1: Soma
  - 2: Axon
  - 3: Basal dendrite
  - 4: Apical dendrite
  - 5+: Custom
- x, y, z: 3D coordinates (micrometers)
- R: Radius at that point (micrometers)
- P: Parent point (-1 for root)

Example:

```plaintext
# Example SWC file
1 1  0.0000  0.0000  0.0000  6.8127 -1
2 2 -7.1877 -4.2836  3.0000  1.2300  1
3 2 -11.2377 -7.2236  3.0600  1.2300  2
4 2 -11.2377 -7.2236  3.0600  0.5550  3
```

Each downloaded file holds the exact bytes of the standardized (CNG) SWC file on NeuroMorpho.org, from `https://neuromorpho.org/dableFiles/<archive>/CNG version/<neuron_name>.CNG.swc`. `neuromorphopy` saves it as `downloads/<neuron_name>.swc`.

## Metadata CSV

When downloading neurons, neuromorphopy automatically saves metadata in CSV format. This includes:

- neuron_name: Unique identifier
- brain_region: Anatomical location
- cell_type: Morphological classification
- species: Source organism
- archive: Original data source
- reconstruction_software: Tool used for reconstruction

The metadata fields match the query fields available through the NeuroMorpho API.

Text columns are normalized: list values are joined with `, `, letters are lowercased, and a space or comma between two words becomes `_` (for example, `["neocortex", "layer 5"]` becomes `neocortex, layer_5`). `neuron_name`, `note`, `png_url`, numeric columns, and missing values are kept as the API sent them.

## Download Manifest

`download_manifest.csv`, in the output directory, has one row for each neuron with the outcome of its latest download attempt: the URL, HTTP status, attempt count, error, byte count, SWC line counts, sha256, and `ok`.

A later `download` run with the same output directory skips a neuron only when its row has `ok` equal to `True` and its file still has the recorded sha256. The run tries every other neuron again, including neurons that failed with HTTP 404. A file from an older `neuromorphopy` version has no manifest row, so the next run downloads it again.

`neuromorpho download` exits with code 1 when any download fails.
