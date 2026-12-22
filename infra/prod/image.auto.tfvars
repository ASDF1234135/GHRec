# The image the ECS task runs. Change it in a PR to deploy; CD builds and pushes <sha7> on every merge to main.
image = "643356384256.dkr.ecr.ap-southeast-2.amazonaws.com/ghrec-prod:5412d0e"
# Used once, to create the API function; cd.yml deploys it from then on.
api_image = "643356384256.dkr.ecr.ap-southeast-2.amazonaws.com/ghrec-prod:api-bootstrap"
