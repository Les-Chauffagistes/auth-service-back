-- CreateEnum
CREATE TYPE "deletion_ack_status" AS ENUM ('done', 'blocked');

-- CreateTable
CREATE TABLE "account_deletions" (
    "user_id" BIGINT NOT NULL,
    "requested_at" TIMESTAMPTZ(6) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "completed_at" TIMESTAMPTZ(6),

    CONSTRAINT "account_deletions_pkey" PRIMARY KEY ("user_id")
);

-- CreateTable
CREATE TABLE "account_deletion_acks" (
    "user_id" BIGINT NOT NULL,
    "service" TEXT NOT NULL,
    "status" "deletion_ack_status" NOT NULL,
    "reason" TEXT,
    "updated_at" TIMESTAMPTZ(6) NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT "account_deletion_acks_pkey" PRIMARY KEY ("user_id","service")
);

-- AddForeignKey
ALTER TABLE "account_deletion_acks" ADD CONSTRAINT "account_deletion_acks_user_id_fkey" FOREIGN KEY ("user_id") REFERENCES "account_deletions"("user_id") ON DELETE CASCADE ON UPDATE CASCADE;
