A standalone Python utility for extracting media from old Macromedia Director files. It runs locally on Windows, macOS and Linux, without requiring Director itself.

The script understands Director's resource container and cast-member structure, rather than merely scanning files for familiar image signatures. This matters because Director frequently stored imported artwork in its proprietary `BITD` bitmap format.&#x20;

## **Extraction capabilities**

| Media                    | Output    | Support                        |
| ------------------------ | --------- | ------------------------------ |
| Native Director bitmaps  | PNG       | 1, 2, 4, 8, 16 and 32-bit      |
| Embedded JPEG images     | JPG       | Supported                      |
| Embedded GIF images      | GIF       | Supported                      |
| Embedded PNG images      | PNG       | Supported                      |
| Standard Windows bitmaps | BMP / PNG | Supported                      |
| Uncompressed sound       | WAV       | Partial                        |
| Embedded AIFF audio      | AIFF      | Supported                      |
| Embedded video           | AVI       | Partial                        |
| Embedded Flash movies    | SWF       | Partial                        |
| Text cast members        | TXT       | Supported                      |
| Colour palettes          | GPL       | Supported for recognized CLUTs |
| Lingo bytecode           | Binary    | Raw extraction                 |
| Unknown resources        | Binary    | Raw extraction                 |

It also supports batch processing, recursive directory scanning, custom output directories, bitmap transparency where recoverable, and a JSON manifest documenting the recovered resources and any decoding problems.

## **1. Installation**

You need Python 3.9 or later, and Pillow for image conversion. Open a command prompt and run:

```
python -m pip install Pillow
```

No other Python packages are required.

## **2. Usage**

**Extract a single Director file:**

```
python director_extract.py "C:\Media\example.dir"
```

**Extract every Director file in a folder:**

```
python director_extract.py "C:\Media"
```

**Include all subdirectories:**

```
python director_extract.py "C:\Media" -r
```

**Specify an output directory:**

```
python director_extract.py "C:\Media" -r -o "C:\Extracted"
```

**Extract without retaining routine raw binary dumps:**

```
python director_extract.py example.dir --no-raw
```

**Enable embedded 32-bit alpha transparency:**

```
python director_extract.py example.dir --alpha32
```

## **3. Output structure**

Each Director file gets its own extraction folder, organized approximately as follows:

&#x20;**example.dir_extracted/**

   **images/**

      PNG, JPEG, GIF, BMP

   **audio/**

      Converted WAV files

   **media/**

      Embedded audio, video and Flash

   **text/**

      Recovered text cast members

   **palettes/**

      GIMP-compatible colour palettes

   **raw/**

      Original binary resources

**manifest.json**

Resource index, metadata and decoding warnings

The original files are never modified or overwritten.

## **4. Compatibility and limitations**

Director's file format changed considerably over its lifetime. I've primarily targeted uncompressed Director 4–10 containers, including both Macintosh and Windows byte orders.

| Extension | Description             | Compatibility   |
| --------- | ----------------------- | --------------- |
| `.DIR`    | Editable Director movie | Primary target  |
| `.CST`    | External cast library   | Primary target  |
| `.DXR`    | Protected movie         | Partial         |
| `.CXT`    | Protected cast library  | Partial         |
| `.DCR`    | Shockwave movie         | Limited         |
| `.CCT`    | Shockwave cast library  | Limited         |
| `.MMM`    | Early Director movie    | Not implemented |

Compressed Shockwave containers may need to be converted first using [ProjectorRays](https://github.com/ProjectorRays/ProjectorRays?utm_source=chatgpt.com), an open-source Director decompiler.&#x20;

Other limitations include externally linked media, proprietary audio codecs, QuickTime reconstruction, palette changes during playback, and transparency produced by Director's compositing modes rather than stored in the bitmap itself.

## **5. Testing**

I've successfully tested the script against synthetic files covering:

- Big-endian and little-endian Director containers.
- Resource maps and cast-member associations.
- Compressed indexed-colour bitmaps and custom palettes.
- PCM audio extraction.
- Text extraction.
- Embedded JPEG, PNG, GIF and BMP recovery.

**I haven't yet tested it against an authentic Director movie.** Consider this a functional first iteration rather than a mature universal extractor.

If you upload one or two of the actual `.DIR` files you're interested in, I can test the extractor against them, identify their Director version and resource types, and refine the script accordingly. That would be particularly worthwhile if you're looking to recover artwork from old multimedia CD-ROMs or games.
