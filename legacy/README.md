# irriflate 2 (legacy)

The previous irriflate: one Python file, interactive prompts in wire order,
optional recipes. Kept here so it keeps working for anyone who uses it. The
last state of the repo before the rewrite is tagged `v2-final`.

```
python3 irriflate.py [--errors] [--colors] [--gzip] [--png] [--file FILE]
                     [--recipe RECIPE] [--output OUTPUT]
```

No dependencies beyond the Python standard library. Recipes are in
`recipes/`; the format is described in the `v2-final` README.

## Screenshots

From the `v2-final` README.

Fixed mode:
![Fixed mode](images/irriflate01.png)

Stored mode:
![Stored mode](images/irriflate02.png)

Dynamic mode:
![Dynamic mode](images/dynamic.png)

Decompressing that result using phpcli:
![php](images/php.png)

ASCII printable compressed data, in CyberChef:
![CyberChef](images/cyberchef.png)

Using the Code-Length-Code of 16 (repeat previous huffman bitlength 3-6
times) as the first Code Length Code (there would be no previous code to
repeat):
![Code 16 first](images/code16.png)
