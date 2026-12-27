vinakit for Windows
===================

Double-click vinakit.exe.

Windows will probably say "Windows protected your PC" the first time.
This build is not code-signed -- signing needs a certificate bought from a
certificate authority -- so SmartScreen has nothing to check it against.
Choose "More info" and then "Run anyway" if you trust where you got it
from.

Everything the app needs is in this folder, including AutoDock Vina. Keep
the folder together: vinakit.exe will not run on its own.

Not included, because they are not ours to redistribute:

  * MODELLER, for rebuilding missing residues and side chains. Free for
    academic use with a licence key: https://salilab.org/modeller/
  * reduce, for hydrogen placement with His/Asn/Gln flip optimisation.

Without them the app still runs. It says which backends it found and what
each one would have been used for, under "Environment", and every result
records which path it actually took.

Runs are written to your home folder by default. The results folder can be
changed in the sidebar.

Licences for the bundled third-party components are in licences/.
