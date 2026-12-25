# How the project's two images are built (services/*/Dockerfile), for `just
# images` (scripts/images.py) and for CI (docker/bake-action). Both load the
# images into Docker's own store; neither pushes one (C93 of the milestone 9
# breakdown).

# The tag of both: the commit, as `python scripts/images.py tag` prints it.
variable "IMAGE_TAG" {
  default = null
}

# Not empty to read the layer cache kept in GitHub's Actions cache, and to write
# it too. CI sets the first always and the second on main alone.
variable "IMAGE_GHA_CACHE" {
  default = ""
}

variable "IMAGE_SAVE_CACHE" {
  default = ""
}

group "default" {
  targets = ["slm-ocr-api", "slm-ocr-worker"]
}

target "image" {
  name       = image
  matrix     = { image = ["slm-ocr-api", "slm-ocr-worker"] }
  context    = "."
  dockerfile = "services/${trimprefix(image, "slm-ocr-")}/Dockerfile"
  tags       = ["${image}:${IMAGE_TAG}"]
  output     = ["type=docker"]
  # No attestation beside the image, which would make a list of it.
  attest     = ["type=provenance,disabled=true"]
  cache-from = IMAGE_GHA_CACHE != "" ? ["type=gha,scope=${image}"] : []
  cache-to   = IMAGE_SAVE_CACHE != "" ? ["type=gha,scope=${image},mode=max"] : []
}
