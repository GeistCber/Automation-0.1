"""Reviewed runtime upgrade for the original 0.5 implementation set.

The release digest, prompt and all business files remain immutable. Resolve
the complete old code map to one runtime, never a per-file choice of versions.
An unrelated or incomplete map receives no substitutions.
"""

from kernel03.graph import digest


ORIGINAL_CODE = "0fffaa972a309b110ea5f047e5f89ae67c52610bc23de0004d898da51c4bb530"
ADMISSION = {
    "pull05/broker.py": "d226519d88ddcdb1df6a58f57d0d376970c47c9acaf6a6885bafa0da5209be8a",
    "pull05/bridge.py": "94e3cedbf8a31397358064b93c446fb88bbe6d338446226d24158c6dda7ee827",
    "pull05/plan.py": "f7c5c0df0aa20f5b5e4a69e6d3d4aa260509cd69ef32ddf26299734b1a3dd9ea",
    "pull05/relay.py": "71bbc1e5d925b1772d94c60be14e72aeb1596b05c6a2811f7edf0470dbc083cf",
    "pull05/packages.py": "5aa62a7d7348e40df104eba820935d9b9246ed93edc9b153a55e9e80a82812ea",
    "pull05/dispatch.py": "fe6c3370a1230be783cec1270a6105df68457a86db295fc7badcfd499875b268",
    "pull05/material.py": "90715bb8ac3837d30e281464a62bb0466538d33acfa5d7ef7bf1674406779b10",
    "pull05/publication.py": "4742509542ee9549626a47b19d3e334543ac13dc6621accbe515e425b73bbf97",
}


# The native bridge now defers slot and presence reads to the scheduler. Pin both
# files as a unit. Keep the prior admission map and the published manifest intact.
SCHEDULER_READS = {
    "pull05/bridge.py": "19f5cd371ac97db767af86c0abd2872fbe0d52222a0756875a2d84033691ea65",
    "pull05/scheduler.py": "462c1ea80bc207dc7c3d27300c0cacc50869f20fd2da454e95623ce235cfd323",
}


# Existing prompts, grants and asset-only manifests do not opt into stage dispatch.
# Pin the new admission, confirmation and evidence paths together, including the helper.
STAGE_INPUTS = {
    "pull05/broker.py": "2287ebf84bdc5c519fc19abaa49431229f8e1e7f9f8676ebbb3a5678985cbcd7",
    "pull05/material.py": "2ef2d32e1e3a5876307902a4743318f7d28e5a8372a1296334bc33773b28a9b7",
    "pull05/plan.py": "0c22bb6380efdbd76c1c66641809d5ff9aea1eacd5fff64085ad905bf1b9c325",
    "pull05/relay.py": "8b38c2a38852d22edb80eb0a945a0c6c343467fa4f38d3ce511478ad631406c5",
    "pull05/skills.py": "c90a56afe6b75245c1aec1d4a2e86f7ce48c120c8b08904d156551cf758ab0ab",
}


# One reviewed scheduling implementation. Existing plans keep their original contracts.
CONTINUATIONS = {
    "pull05/bridge.py": "258880143dac696e85a6a017493ffd8388f88ce2b2c086a4b515cb199419a3c4",
    "pull05/broker.py": "614d9025d7b6e6986bba0ef2e3ead8d0287ddc6f16d17494354f853b600489ff",
    "pull05/plan.py": "ef0111db7d96d8d6ea78dacf8213c2b2de7b06c3b6e790dfa73109b14fcd7f78",
    "pull05/queued_flow.py": "1dd4e17539e5b58b2b55a7d3b150162cddc52540d3991997931eb3b44145f5d7",
    "pull05/relay.py": "9d96ef1c51c2058bb8220c3af1989c0b71736c16d2191a4018276c1f7a1d0cb8",
}


# Both native stop deduplication and reconciliation must recognize the same receipt.
INTERRUPTED_SUBMISSIONS = {
    "pull05/bridge.py": "bdeeed1a5541175a822ba1a939938451d018d7be0d0b70f8b2c365db09951870",
    "pull05/broker.py": "da10b64f9fe11cd4998d3cc4ee810e6094bebdc3eb3f413b233c3b5d0ba9c890",
}


# Check the frozen queue during verification and the original approval before handoff.
CRASH_RECOVERY = {
    "pull05/broker.py": "64893765a7c95032c5a92f66bdbc475441b0fec7b50fbf300bc9e85cdb556a98",
    "pull05/ownership.py": "9b859f47a76b367dd50c3cbf22d17d2ab37c63fea353ac421feed88038bd0c0d",
}


# A separate route contract keeps older plan shapes and installed manifests intact.
HOST_HANDOFF = {
    "pull05/bridge.py": "0c2111a0740dde6139ccdad1f9af516ddbe25c5a40357902fd2d5077cda1089d",
    "pull05/broker.py": "588022d7d9cdbbc3ab976653771942658e6216d30efce6794790ef6f0a5099bf",
    "pull05/ownership.py": "7cd0322c3c429d3f449271b550300451382c16853f22d8ae55392ccd068db390",
    "pull05/plan.py": "1c91f858dd8356cbc6dc8592f97902c1f28b38407fe589e00024043f0e700932",
    "pull05/queued_flow.py": "d01b2ee7ffeaafcfedd7b96500b6fdbc0ac321aca0c643c8f44f1324d041d972",
    "pull05/relay.py": "2a299cf1cc2f6f98e1a099e1c7aeb9298b416d2df117fa223044bd254989497a",
    "pull05/scheduler.py": "74ed518cc45482452857ab80ff6d5df17c9ac0c88190890c6fcda44316453ada",
}


# Reconcile the sender, receiver and local slot using the same frozen evidence.
HANDOFF_RECOVERY = {
    "pull05/broker.py": "4c98a9f8b19038eb31c3dff92cfd9027719eec4cf471be77776cc079e4472899",
    "pull05/plan.py": "40d74d5ea840decd5e6cebed2c65a4c9bb81edff2f589cf49c02f26137858bde",
    "pull05/relay.py": "981f82da81f2d56c46e74aed2dd769a0dc32f3442f5995deb648eda943c4721a",
    "pull05/scheduler.py": "7b46a29b009db611498405779de3b6d656ea16af3d111720e0f4abcd26a41850",
}


# Only the explicitly selected body-receiving adapter supplies the submit hook.
CONTROLLED_SUBMIT = {
    "pull05/broker.py": "e077a7f6980d48e631bfd2b40ec6e211b6dec81651a6800f0b58a29da2973c1f",
}


def installed_code(code):
    if digest(code) == ORIGINAL_CODE:
        return {
            **code,
            **ADMISSION,
            **SCHEDULER_READS,
            **STAGE_INPUTS,
            **CONTINUATIONS,
            **INTERRUPTED_SUBMISSIONS,
            **CRASH_RECOVERY,
            **HOST_HANDOFF,
            **HANDOFF_RECOVERY,
            **CONTROLLED_SUBMIT,
        }
    return code
