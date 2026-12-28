"""
References for the tools a run actually used.

A generated methods paragraph is only useful if its citation list is
right, and a wrong citation in a submitted manuscript is the author's
problem, not the tool's. Two rules follow from that.

First, nothing is cited unless the run used it. The list is assembled
from what the run's own log and resolved configuration record, so a run
that never touched AlphaFold does not cite AlphaFold, and a run whose
protomer enumeration was disabled does not cite Dimorphite-DL. A
citation list padded with every dependency is worse than a short one: it
claims methods that were not used.

Second, every entry carries a DOI where one exists, because a DOI is
checkable in seconds and a formatted reference string is not. These were
transcribed by hand and are offered for convenience; the generated
report says plainly that they must be verified before submission, and
that journals differ on how software is cited.

Database citations move. UniProt and PubChem publish a new database
issue most years, and citing a 2023 paper for data pulled in 2027 is
wrong in a way no tool can detect. Those entries are marked so the
report can say which ones to check for a newer version.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Citation:
    """One reference, with the key a run matches it by."""

    key: str
    text: str
    doi: str = ""
    #: True for database papers that are superseded most years.
    annual: bool = False
    #: Cited as software rather than a paper.
    software: bool = False

    def formatted(self) -> str:
        parts = [self.text]
        if self.doi:
            parts.append(f"doi:{self.doi}")
        return " ".join(parts)


REGISTRY: dict[str, Citation] = {
    "admet_ai": Citation(
        "admet_ai",
        "Swanson K, Walther P, Leitz J, Mukherjee S, Wu JC, Shivnaraine RV, "
        "Zou J. ADMET-AI: a machine learning ADMET platform for evaluation "
        "of large-scale chemical libraries. Bioinformatics. "
        "2024;40(7):btae416.",
        "10.1093/bioinformatics/btae416",
    ),
    "tdc": Citation(
        "tdc",
        "Huang K, Fu T, Gao W, Zhao Y, Roohani Y, Leskovec J, Coley CW, "
        "Xiao C, Sun J, Zitnik M. Therapeutics Data Commons: Machine "
        "Learning Datasets and Tasks for Drug Discovery and Development. "
        "Proc Neural Inf Process Syst Track Datasets Benchmarks. 2021.",
        "",
    ),
    "chemprop": Citation(
        "chemprop",
        "Heid E, Greenman KP, Chung Y, Li SC, Graff DE, Vermeire FH, Wu H, "
        "Green WH, McGill CJ. Chemprop: A Machine Learning Package for "
        "Chemical Property Prediction. J Chem Inf Model. "
        "2024;64(1):9-17.",
        "10.1021/acs.jcim.3c01250",
    ),
    "vina12": Citation(
        "vina12",
        "Eberhardt J, Santos-Martins D, Tillack AF, Forli S. AutoDock Vina "
        "1.2.0: New Docking Methods, Expanded Force Field, and Python "
        "Bindings. J Chem Inf Model. 2021;61(8):3891-3898.",
        "10.1021/acs.jcim.1c00203",
    ),
    "vina": Citation(
        "vina",
        "Trott O, Olson AJ. AutoDock Vina: improving the speed and accuracy "
        "of docking with a new scoring function, efficient optimization, and "
        "multithreading. J Comput Chem. 2010;31(2):455-461.",
        "10.1002/jcc.21334",
    ),
    "vinardo": Citation(
        "vinardo",
        "Quiroga R, Villarreal MA. Vinardo: A Scoring Function Based on "
        "Autodock Vina Improves Scoring, Docking, and Virtual Screening. "
        "PLoS One. 2016;11(5):e0155183.",
        "10.1371/journal.pone.0155183",
    ),
    "rdkit": Citation(
        "rdkit",
        "RDKit: Open-source cheminformatics. https://www.rdkit.org",
        software=True,
    ),
    "openbabel": Citation(
        "openbabel",
        "O'Boyle NM, Banck M, James CA, Morley C, Vandermeersch T, Hutchison "
        "GR. Open Babel: An open chemical toolbox. J Cheminform. 2011;3:33.",
        "10.1186/1758-2946-3-33",
    ),
    "meeko": Citation(
        "meeko",
        "Meeko: preparation of small molecules for AutoDock. Forli Lab, "
        "Scripps Research. https://github.com/forlilab/Meeko",
        software=True,
    ),
    "prolif": Citation(
        "prolif",
        "Bouysset C, Fiorucci S. ProLIF: a library to encode molecular "
        "interactions as fingerprints. J Cheminform. 2021;13:72.",
        "10.1186/s13321-021-00548-6",
    ),
    "mdanalysis": Citation(
        "mdanalysis",
        "Michaud-Agrawal N, Denning EJ, Woolf TB, Beckstein O. MDAnalysis: A "
        "toolkit for the analysis of molecular dynamics simulations. J Comput "
        "Chem. 2011;32(10):2319-2327.",
        "10.1002/jcc.21787",
    ),
    "dimorphite": Citation(
        "dimorphite",
        "Ropp PJ, Kaminsky JC, Yablonski S, Durrant JD. Dimorphite-DL: an "
        "open-source program for enumerating the ionization states of "
        "drug-like small molecules. J Cheminform. 2019;11:14.",
        "10.1186/s13321-019-0336-9",
    ),
    "pdb": Citation(
        "pdb",
        "Berman HM, Westbrook J, Feng Z, et al. The Protein Data Bank. "
        "Nucleic Acids Res. 2000;28(1):235-242.",
        "10.1093/nar/28.1.235",
    ),
    "uniprot": Citation(
        "uniprot",
        "The UniProt Consortium. UniProt: the Universal Protein "
        "Knowledgebase. Nucleic Acids Res. (annual database issue).",
        annual=True,
    ),
    "alphafold": Citation(
        "alphafold",
        "Jumper J, Evans R, Pritzel A, et al. Highly accurate protein "
        "structure prediction with AlphaFold. Nature. 2021;596:583-589.",
        "10.1038/s41586-021-03819-2",
    ),
    "alphafolddb": Citation(
        "alphafolddb",
        "Varadi M, Anyango S, Deshpande M, et al. AlphaFold Protein Structure "
        "Database: massively expanding the structural coverage of "
        "protein-sequence space with high-accuracy models. Nucleic Acids Res. "
        "2022;50:D439-D444.",
        "10.1093/nar/gkab1061",
        annual=True,
    ),
    "pubchem": Citation(
        "pubchem",
        "Kim S, Chen J, Cheng T, et al. PubChem 2023 update. Nucleic Acids "
        "Res. 2023;51:D1373-D1380.",
        "10.1093/nar/gkac956",
        annual=True,
    ),
    "biopython": Citation(
        "biopython",
        "Cock PJA, Antao T, Chang JT, et al. Biopython: freely available "
        "Python tools for computational molecular biology and "
        "bioinformatics. Bioinformatics. 2009;25(11):1422-1423.",
        "10.1093/bioinformatics/btp163",
    ),
    "gemmi": Citation(
        "gemmi",
        "Wojdyr M. GEMMI: A library for structural biology. J Open Source "
        "Softw. 2022;7(73):4200.",
        "10.21105/joss.04200",
    ),
    "openmm": Citation(
        "openmm",
        "Eastman P, Swails J, Chodera JD, et al. OpenMM 7: Rapid development "
        "of high performance algorithms for molecular dynamics. PLoS Comput "
        "Biol. 2017;13(7):e1005659.",
        "10.1371/journal.pcbi.1005659",
    ),
    "qed": Citation(
        "qed",
        "Bickerton GR, Paolini GV, Besnard J, Muresan S, Hopkins AL. "
        "Quantifying the chemical beauty of drugs. Nat Chem. 2012;4:90-98.",
        "10.1038/nchem.1243",
    ),
    "sascore": Citation(
        "sascore",
        "Ertl P, Schuffenhauer A. Estimation of synthetic accessibility score "
        "of drug-like molecules based on molecular complexity and fragment "
        "contributions. J Cheminform. 2009;1:8.",
        "10.1186/1758-2946-1-8",
    ),
    "boiledegg": Citation(
        "boiledegg",
        "Daina A, Zoete V. A BOILED-Egg To Predict Gastrointestinal "
        "Absorption and Brain Penetration of Small Molecules. ChemMedChem. "
        "2016;11(11):1117-1121.",
        "10.1002/cmdc.201600182",
    ),
    "lipinski": Citation(
        "lipinski",
        "Lipinski CA, Lombardo F, Dominy BW, Feeney PJ. Experimental and "
        "computational approaches to estimate solubility and permeability in "
        "drug discovery and development settings. Adv Drug Deliv Rev. "
        "2001;46(1-3):3-26.",
        "10.1016/s0169-409x(00)00129-0",
    ),
    "veber": Citation(
        "veber",
        "Veber DF, Johnson SR, Cheng HY, Smith BR, Ward KW, Kopple KD. "
        "Molecular properties that influence the oral bioavailability of drug "
        "candidates. J Med Chem. 2002;45(12):2615-2623.",
        "10.1021/jm020017n",
    ),
    "pains": Citation(
        "pains",
        "Baell JB, Holloway GA. New substructure filters for removal of pan "
        "assay interference compounds (PAINS) from screening libraries and "
        "for their exclusion in bioassays. J Med Chem. 2010;53(7):2719-2740.",
        "10.1021/jm901137j",
    ),
}

VERIFY_NOTE = (
    "These references were assembled by vinakit from the tools this run "
    "actually used. Check each against the publisher before submitting: "
    "journals differ on how software is cited, and database papers "
    "(marked *) are superseded most years, so cite the issue current when "
    "you accessed the data."
)


def lookup(keys: list[str]) -> list[Citation]:
    """Resolve keys to citations, keeping the given order and dropping
    anything unknown rather than inventing a reference for it."""
    out: list[Citation] = []
    for key in keys:
        found = REGISTRY.get(key)
        if found is not None and found not in out:
            out.append(found)
    return out
